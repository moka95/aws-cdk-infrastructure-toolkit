from __future__ import annotations

from aws_cdk import ArnFormat, Duration, RemovalPolicy, Stack
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cw_actions
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_destinations as destinations
from aws_cdk import aws_sns as sns
from aws_cdk import aws_sqs as sqs
from constructs import Construct

from ._nag import acknowledge
from ._validation import require_range
from .compute import MonitoredFunction


class EventBusWithArchive(Construct):
    """Custom EventBridge bus with an archive for replay and resilient rule targets.

    Every target added through :meth:`route_to_function` or :meth:`route_to_queue` gets bounded
    retries, a maximum event age and a shared, encrypted dead-letter queue with an alarm, so
    failed deliveries can be investigated before the finite DLQ retention expires.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        event_bus_name: str | None = None,
        archive_retention_days: int = 30,
        removal_policy: RemovalPolicy = RemovalPolicy.RETAIN,
        alarm_topic: sns.ITopic | None = None,
    ) -> None:
        require_range("archive_retention_days", archive_retention_days, 0, 3650)
        super().__init__(scope, construct_id)
        self.event_bus = events.EventBus(self, "Bus", event_bus_name=event_bus_name)
        self.event_bus.apply_removal_policy(removal_policy)
        self.archive = None
        if archive_retention_days:
            self.archive = self.event_bus.archive(
                "Archive",
                description="Replayable copy of all events on this bus",
                event_pattern=events.EventPattern(account=[self.event_bus.stack.account]),
                retention=Duration.days(archive_retention_days),
            )
            self.archive.apply_removal_policy(removal_policy)
        self.dead_letter_queue = sqs.Queue(
            self, "TargetDeadLetterQueue", encryption=sqs.QueueEncryption.SQS_MANAGED,
            enforce_ssl=True, retention_period=Duration.days(14), removal_policy=removal_policy,
        )
        acknowledge(self.dead_letter_queue, "AwsSolutions-SQS3",
                    "This queue is itself the dead-letter queue for EventBridge targets.")
        self.dlq_alarm = cloudwatch.Alarm(
            self, "FailedDeliveries",
            alarm_description="EventBridge could not deliver events to a target",
            metric=self.dead_letter_queue.metric_approximate_number_of_messages_visible(
                period=Duration.minutes(5), statistic="max"),
            threshold=1, evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        self.alarms = [self.dlq_alarm]
        if alarm_topic is not None:
            self.dlq_alarm.add_alarm_action(cw_actions.SnsAction(alarm_topic))

    def _rule(self, rule_id: str, pattern: events.EventPattern, description: str | None
              ) -> events.Rule:
        return events.Rule(self, rule_id, event_bus=self.event_bus, event_pattern=pattern,
                           description=description)

    def route_to_function(
        self,
        rule_id: str,
        pattern: events.EventPattern,
        function: MonitoredFunction | lambda_.IFunction,
        *,
        retry_attempts: int = 8,
        max_event_age_hours: int = 6,
        description: str | None = None,
    ) -> events.Rule:
        require_range("retry_attempts", retry_attempts, 0, 185)
        require_range("max_event_age_hours", max_event_age_hours, 1, 24)
        fn = function.function if isinstance(function, MonitoredFunction) else function
        # EventBridge's DLQ handles delivery to Lambda; async handler errors need a separate
        # Lambda destination. This configuration applies to every async source of the function.
        if fn.node.try_find_child("EventInvokeConfig") is None:
            fn.configure_async_invoke(
                retry_attempts=2, max_event_age=Duration.hours(min(max_event_age_hours, 6)),
                on_failure=destinations.SqsDestination(self.dead_letter_queue))
        rule = self._rule(rule_id, pattern, description)
        rule.add_target(targets.LambdaFunction(
            fn, dead_letter_queue=self.dead_letter_queue, retry_attempts=retry_attempts,
            max_event_age=Duration.hours(max_event_age_hours)))
        return rule

    def route_to_queue(
        self,
        rule_id: str,
        pattern: events.EventPattern,
        queue: sqs.IQueue,
        *,
        retry_attempts: int = 8,
        max_event_age_hours: int = 6,
        description: str | None = None,
    ) -> events.Rule:
        require_range("retry_attempts", retry_attempts, 0, 185)
        require_range("max_event_age_hours", max_event_age_hours, 1, 24)
        rule = self._rule(rule_id, pattern, description)
        rule.add_target(targets.SqsQueue(
            queue, dead_letter_queue=self.dead_letter_queue, retry_attempts=retry_attempts,
            max_event_age=Duration.hours(max_event_age_hours)))
        return rule

    def route_to_topic(
        self,
        rule_id: str,
        pattern: events.EventPattern,
        topic: sns.ITopic,
        *,
        message: events.RuleTargetInput | None = None,
        description: str | None = None,
    ) -> events.Rule:
        rule = self._rule(rule_id, pattern, description)
        # Trust this account's rules on this bus. Referencing this specific rule ARN would
        # create a CloudFormation cycle (rule -> target role -> rule).
        publisher = iam.Role(
            rule, "SnsPublisher", assumed_by=iam.ServicePrincipal(
                "events.amazonaws.com", conditions={
                    "ArnLike": {"aws:SourceArn": Stack.of(self).format_arn(
                        service="events", resource="rule",
                        resource_name=f"{self.event_bus.event_bus_name}/*",
                        arn_format=ArnFormat.SLASH_RESOURCE_NAME)},
                    "StringEquals": {"aws:SourceAccount": Stack.of(self).account},
                }))
        # Role-based publishing avoids unsupported SourceAccount conditions in the SNS
        # KMS service-principal policy, and avoids an unrestricted EventBridge topic grant.
        acknowledge(publisher, "AwsSolutions-IAM5[Action::kms:GenerateDataKey*]",
                    "CDK SNS grant_publish grants data-key operations only on the target "
                    "topic's encryption key; no resource wildcard is granted.")
        rule.add_target(targets.SnsTopic(topic, message=message, role=publisher,
                                         authorize_using_role=True,
                                         dead_letter_queue=self.dead_letter_queue,
                                         retry_attempts=8, max_event_age=Duration.hours(6)))
        return rule
