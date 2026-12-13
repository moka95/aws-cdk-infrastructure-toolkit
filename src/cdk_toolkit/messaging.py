from __future__ import annotations

from collections.abc import Sequence

from aws_cdk import Duration, RemovalPolicy, Stack
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cw_actions
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kms as kms
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_lambda_event_sources as event_sources
from aws_cdk import aws_sns as sns
from aws_cdk import aws_sns_subscriptions as subscriptions
from aws_cdk import aws_sqs as sqs
from constructs import Construct

from ._validation import require_emails, require_range
from .compute import MonitoredFunction

# AWS services that publish operational notifications to SNS. A topic encrypted with the
# AWS-managed ``alias/aws/sns`` key cannot receive messages from them, so a customer-managed key
# with an explicit key policy is required.
_PUBLISHING_SERVICES = ("cloudwatch.amazonaws.com", "budgets.amazonaws.com")


class NotificationTopic(Construct):
    """Encrypted, TLS-only SNS topic that CloudWatch alarms, EventBridge and Budgets can use.

    A customer-managed KMS key (rotation enabled) is created because AWS service publishers
    cannot use the AWS-managed SNS key. KMS keys have a monthly cost; pass ``encrypted=False``
    only for non-sensitive notifications if that cost matters.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        display_name: str | None = None,
        email_addresses: Sequence[str] = (),
        encrypted: bool = True,
    ) -> None:
        require_emails("email_addresses", list(email_addresses))
        super().__init__(scope, construct_id)
        account = Stack.of(self).account
        self.key: kms.Key | None = None
        if encrypted:
            self.key = kms.Key(
                self, "Key", enable_key_rotation=True, removal_policy=RemovalPolicy.RETAIN,
                description="Encrypts an operational notification topic",
            )
            self.key.add_to_resource_policy(iam.PolicyStatement(
                sid="AllowAwsServicePublishers",
                principals=[iam.ServicePrincipal(s) for s in _PUBLISHING_SERVICES],
                actions=["kms:Decrypt", "kms:GenerateDataKey*"],
                resources=["*"],
                conditions={"StringEquals": {"aws:SourceAccount": account}},
            ))
        self.topic = sns.Topic(self, "Topic", display_name=display_name, master_key=self.key,
                               enforce_ssl=True)
        self.topic.add_to_resource_policy(iam.PolicyStatement(
            sid="AllowAwsServicePublishers",
            principals=[iam.ServicePrincipal(s) for s in _PUBLISHING_SERVICES],
            actions=["sns:Publish"],
            resources=[self.topic.topic_arn],
            conditions={"StringEquals": {"aws:SourceAccount": account}},
        ))
        for address in email_addresses:
            self.topic.add_subscription(subscriptions.EmailSubscription(address))

    def notify_on(self, *alarms: cloudwatch.IAlarm) -> None:
        """Send ALARM state changes of ``alarms`` to this topic."""
        for alarm in alarms:
            alarm.add_alarm_action(cw_actions.SnsAction(self.topic))


class ResilientQueue(Construct):
    """SQS queue with a dead-letter queue, encryption, TLS-only access and alarms.

    ``add_consumer`` wires a Lambda with partial batch failure reporting and validates the
    visibility timeout (AWS recommends at least six times the function timeout).
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        visibility_timeout_seconds: int = 180,
        max_receive_count: int = 5,
        retention_days: int = 4,
        dlq_retention_days: int = 14,
        fifo: bool = False,
        removal_policy: RemovalPolicy = RemovalPolicy.RETAIN,
        encryption_key: kms.IKey | None = None,
        max_message_age_alarm_seconds: int = 900,
        alarm_topic: sns.ITopic | None = None,
    ) -> None:
        require_range("visibility_timeout_seconds", visibility_timeout_seconds, 0, 43200)
        require_range("max_receive_count", max_receive_count, 1, 1000)
        require_range("retention_days", retention_days, 1, 14)
        require_range("dlq_retention_days", dlq_retention_days, 1, 14)
        if dlq_retention_days < retention_days:
            raise ValueError("dlq_retention_days must be >= retention_days, otherwise messages "
                             "can expire before an operator sees them")
        super().__init__(scope, construct_id)
        encryption = sqs.QueueEncryption.KMS if encryption_key else sqs.QueueEncryption.SQS_MANAGED
        self.dead_letter_queue = sqs.Queue(
            self, "DeadLetterQueue", fifo=fifo or None, encryption=encryption,
            encryption_master_key=encryption_key, enforce_ssl=True,
            retention_period=Duration.days(dlq_retention_days), removal_policy=removal_policy,
        )
        self.queue = sqs.Queue(
            self, "Queue", fifo=fifo or None, encryption=encryption,
            encryption_master_key=encryption_key, enforce_ssl=True,
            visibility_timeout=Duration.seconds(visibility_timeout_seconds),
            retention_period=Duration.days(retention_days),
            receive_message_wait_time=Duration.seconds(20),
            removal_policy=removal_policy,
            content_based_deduplication=True if fifo else None,
            dead_letter_queue=sqs.DeadLetterQueue(max_receive_count=max_receive_count,
                                                  queue=self.dead_letter_queue),
        )
        self.visibility_timeout_seconds = visibility_timeout_seconds
        self.dlq_alarm = cloudwatch.Alarm(
            self, "DeadLetters",
            alarm_description="Messages are in the dead-letter queue and need investigation",
            metric=self.dead_letter_queue.metric_approximate_number_of_messages_visible(
                period=Duration.minutes(5), statistic="max"),
            threshold=1, evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        self.age_alarm = cloudwatch.Alarm(
            self, "OldestMessageAge",
            alarm_description="Queue consumers are falling behind",
            metric=self.queue.metric_approximate_age_of_oldest_message(
                period=Duration.minutes(5), statistic="max"),
            threshold=max_message_age_alarm_seconds, evaluation_periods=3,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        self.alarms = [self.dlq_alarm, self.age_alarm]
        if alarm_topic is not None:
            for alarm in self.alarms:
                alarm.add_alarm_action(cw_actions.SnsAction(alarm_topic))

    def add_consumer(
        self,
        consumer: MonitoredFunction | lambda_.IFunction,
        *,
        batch_size: int = 10,
        max_batching_window_seconds: int = 0,
        max_concurrency: int | None = None,
    ) -> None:
        """Subscribe a Lambda function with ``ReportBatchItemFailures`` enabled."""
        fn = consumer.function if isinstance(consumer, MonitoredFunction) else consumer
        if isinstance(consumer, MonitoredFunction):
            needed = consumer.timeout.to_seconds() * 6 + max_batching_window_seconds
            if self.visibility_timeout_seconds < needed:
                raise ValueError(
                    f"queue visibility timeout ({self.visibility_timeout_seconds}s) must be at "
                    f"least 6x the function timeout ({needed}s); otherwise messages are "
                    "redelivered while still being processed"
                )
        require_range("max_batching_window_seconds", max_batching_window_seconds, 0, 300)
        require_range("batch_size", batch_size, 1, 10 if self.queue.fifo else 10000)
        if self.queue.fifo and max_batching_window_seconds:
            raise ValueError("FIFO queues do not support a batching window")
        if batch_size > 10 and max_batching_window_seconds < 1:
            raise ValueError("batch_size > 10 requires a batching window of at least 1 second")
        if max_concurrency is not None:
            require_range("max_concurrency", max_concurrency, 2, 1000)
        fn.add_event_source(event_sources.SqsEventSource(
            self.queue,
            batch_size=batch_size,
            max_batching_window=Duration.seconds(max_batching_window_seconds)
            if max_batching_window_seconds else None,
            max_concurrency=max_concurrency,
            report_batch_item_failures=True,
        ))
