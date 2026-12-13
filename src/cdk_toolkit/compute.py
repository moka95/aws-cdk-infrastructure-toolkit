from __future__ import annotations

from collections.abc import Sequence

from aws_cdk import Duration, RemovalPolicy
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cw_actions
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_sns as sns
from constructs import Construct

from ._nag import acknowledge
from ._validation import require_range


class MonitoredFunction(Construct):
    """Lambda function with explicit logging, tracing and alarms, and no broad data grants.

    * Dedicated IAM role without AWS managed policies: it may only write to its own log group.
    * JSON structured logs in a dedicated log group with explicit retention.
    * X-Ray active tracing, Graviton (ARM64) by default for lower cost.
    * Error and throttle alarms; optionally notify ``alarm_topic``.
    * Optional reserved concurrency to protect downstream systems and cap cost.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        code: lambda_.Code,
        handler: str,
        runtime: lambda_.Runtime | None = None,
        architecture: lambda_.Architecture | None = None,
        memory_size: int = 256,
        timeout_seconds: int = 30,
        environment: dict[str, str] | None = None,
        description: str | None = None,
        reserved_concurrent_executions: int | None = None,
        log_retention: logs.RetentionDays = logs.RetentionDays.ONE_MONTH,
        tracing: lambda_.Tracing = lambda_.Tracing.ACTIVE,
        alarm_topic: sns.ITopic | None = None,
        error_threshold: int = 1,
        vpc: ec2.IVpc | None = None,
        vpc_subnets: ec2.SubnetSelection | None = None,
        security_groups: Sequence[ec2.ISecurityGroup] | None = None,
    ) -> None:
        require_range("memory_size", memory_size, 128, 10240)
        require_range("timeout_seconds", timeout_seconds, 1, 900)
        require_range("error_threshold", error_threshold, 1, 1_000_000)
        if reserved_concurrent_executions is not None:
            require_range("reserved_concurrent_executions", reserved_concurrent_executions,
                          1, 10_000)
        super().__init__(scope, construct_id)
        self.timeout = Duration.seconds(timeout_seconds)
        self.log_group = logs.LogGroup(self, "Logs", retention=log_retention,
                                       removal_policy=RemovalPolicy.DESTROY)
        self.role = iam.Role(
            self, "Role", assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            description="Execution role scoped to this function's own log group",
        )
        self.log_group.grant_write(self.role)
        if vpc is not None:
            # Lambda manages ENIs on the function's behalf; EC2 requires Resource "*" here.
            self.role.add_to_policy(iam.PolicyStatement(
                actions=["ec2:CreateNetworkInterface", "ec2:DescribeNetworkInterfaces",
                         "ec2:DescribeSubnets", "ec2:DeleteNetworkInterface",
                         "ec2:AssignPrivateIpAddresses", "ec2:UnassignPrivateIpAddresses"],
                resources=["*"],
            ))
        self.function = lambda_.Function(
            self,
            "Function",
            role=self.role,
            runtime=runtime or lambda_.Runtime.PYTHON_3_13,
            architecture=architecture or lambda_.Architecture.ARM_64,
            code=code,
            handler=handler,
            memory_size=memory_size,
            timeout=self.timeout,
            environment=environment,
            description=description,
            reserved_concurrent_executions=reserved_concurrent_executions,
            tracing=tracing,
            logging_format=lambda_.LoggingFormat.JSON,
            log_group=self.log_group,
            vpc=vpc,
            vpc_subnets=vpc_subnets,
            security_groups=list(security_groups) if security_groups else None,
        )
        if runtime is None:
            acknowledge(self.function, "AwsSolutions-L1",
                        "Default runtime is pinned to Python 3.13, which the toolkit's runtime "
                        "code is tested against; pass runtime= to choose a newer one.")
        if tracing != lambda_.Tracing.DISABLED or vpc is not None:
            acknowledge(self.role, "AwsSolutions-IAM5[Resource::*]",
                        "X-Ray trace submission and Lambda VPC ENI management only support "
                        'Resource "*"; no data-plane permissions use wildcards here.')
        self.error_alarm = cloudwatch.Alarm(
            self,
            "Errors",
            alarm_description="Lambda function reported errors",
            metric=self.function.metric_errors(period=Duration.minutes(5), statistic="sum"),
            threshold=error_threshold,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        self.throttle_alarm = cloudwatch.Alarm(
            self,
            "Throttles",
            alarm_description="Lambda function was throttled",
            metric=self.function.metric_throttles(period=Duration.minutes(5), statistic="sum"),
            threshold=1,
            evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        self.alarms = [self.error_alarm, self.throttle_alarm]
        if alarm_topic is not None:
            for alarm in self.alarms:
                alarm.add_alarm_action(cw_actions.SnsAction(alarm_topic))
