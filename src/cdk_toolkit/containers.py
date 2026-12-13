from __future__ import annotations

from collections.abc import Mapping, Sequence

from aws_cdk import Duration, RemovalPolicy
from aws_cdk import aws_applicationautoscaling as appscaling
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cw_actions
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_ecs as ecs
from aws_cdk import aws_logs as logs
from aws_cdk import aws_sns as sns
from aws_cdk import aws_sqs as sqs
from constructs import Construct

from ._validation import require_range

# Valid Fargate CPU (units) -> memory (MiB) combinations for the common sizes.
_FARGATE_MEMORY = {
    256: range(512, 2049, 512),
    512: range(1024, 4097, 1024),
    1024: range(2048, 8193, 1024),
    2048: range(4096, 16385, 1024),
    4096: range(8192, 30721, 1024),
}


class FargateWorkerService(Construct):
    """Private ECS Fargate service for background workers (no inbound traffic).

    * Runs in private subnets without public IPs; the security group allows no ingress.
    * Read-only root filesystem, no privileged mode, ECS Exec disabled by default.
    * Deployment circuit breaker with automatic rollback.
    * Logs with explicit retention; Container Insights enabled (adds CloudWatch cost).
    * Secrets are injected from Secrets Manager / SSM by ECS, never as plain environment values.
    * :meth:`scale_on_queue` adds step scaling on SQS backlog.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        vpc: ec2.IVpc,
        image: ecs.ContainerImage,
        cpu: int = 256,
        memory_limit_mib: int = 512,
        desired_count: int = 1,
        environment: Mapping[str, str] | None = None,
        secrets: Mapping[str, ecs.Secret] | None = None,
        command: Sequence[str] | None = None,
        cpu_architecture: ecs.CpuArchitecture | None = None,
        vpc_subnets: ec2.SubnetSelection | None = None,
        container_insights: bool = True,
        log_retention: logs.RetentionDays = logs.RetentionDays.ONE_MONTH,
        alarm_topic: sns.ITopic | None = None,
    ) -> None:
        if cpu not in _FARGATE_MEMORY:
            raise ValueError(f"cpu must be one of {sorted(_FARGATE_MEMORY)}")
        if memory_limit_mib not in _FARGATE_MEMORY[cpu]:
            raise ValueError(f"memory_limit_mib {memory_limit_mib} is not valid for cpu {cpu}")
        require_range("desired_count", desired_count, 0, 100)
        super().__init__(scope, construct_id)
        self.cluster = ecs.Cluster(
            self, "Cluster", vpc=vpc,
            container_insights_v2=ecs.ContainerInsights.ENABLED if container_insights
            else ecs.ContainerInsights.DISABLED,
        )
        self.task_definition = ecs.FargateTaskDefinition(
            self, "TaskDefinition", cpu=cpu, memory_limit_mib=memory_limit_mib,
            runtime_platform=ecs.RuntimePlatform(
                cpu_architecture=cpu_architecture or ecs.CpuArchitecture.X86_64,
                operating_system_family=ecs.OperatingSystemFamily.LINUX),
        )
        self.log_group = logs.LogGroup(self, "Logs", retention=log_retention,
                                       removal_policy=RemovalPolicy.DESTROY)
        self.container = self.task_definition.add_container(
            "Worker",
            image=image,
            command=list(command) if command else None,
            environment=dict(environment or {}),
            secrets=dict(secrets or {}),
            readonly_root_filesystem=True,
            privileged=False,
            logging=ecs.LogDriver.aws_logs(stream_prefix="worker", log_group=self.log_group),
        )
        self.security_group = ec2.SecurityGroup(
            self, "SecurityGroup", vpc=vpc, allow_all_outbound=True,
            description="Worker tasks: no inbound access",
        )
        self.service = ecs.FargateService(
            self, "Service",
            cluster=self.cluster,
            task_definition=self.task_definition,
            desired_count=desired_count,
            assign_public_ip=False,
            vpc_subnets=vpc_subnets or ec2.SubnetSelection(
                subnet_type=ec2.SubnetType.PRIVATE_WITH_EGRESS),
            security_groups=[self.security_group],
            circuit_breaker=ecs.DeploymentCircuitBreaker(enable=True, rollback=True),
            min_healthy_percent=100,
            max_healthy_percent=200,
            enable_execute_command=False,
        )
        self.cpu_alarm = cloudwatch.Alarm(
            self, "HighCpu",
            alarm_description="Worker CPU utilization is high",
            metric=self.service.metric_cpu_utilization(period=Duration.minutes(5)),
            threshold=85, evaluation_periods=3,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        self.alarms = [self.cpu_alarm]
        if alarm_topic is not None:
            self.cpu_alarm.add_alarm_action(cw_actions.SnsAction(alarm_topic))

    def scale_on_queue(
        self,
        queue: sqs.IQueue,
        *,
        min_tasks: int = 0,
        max_tasks: int = 4,
        messages_per_task: int = 100,
    ) -> None:
        """Scale tasks with the queue backlog and grant the task role permission to consume."""
        require_range("min_tasks", min_tasks, 0, 100)
        require_range("max_tasks", max_tasks, max(1, min_tasks), 100)
        require_range("messages_per_task", messages_per_task, 1, 100000)
        queue.grant_consume_messages(self.task_definition.task_role)
        scaling = self.service.auto_scale_task_count(min_capacity=min_tasks,
                                                     max_capacity=max_tasks)
        scaling.scale_on_metric(
            "QueueBacklog",
            metric=queue.metric_approximate_number_of_messages_visible(
                period=Duration.minutes(1), statistic="max"),
            scaling_steps=[
                appscaling.ScalingInterval(upper=0, change=-1),
                *([appscaling.ScalingInterval(lower=1, change=+1)]
                  if messages_per_task > 1 else []),
                appscaling.ScalingInterval(lower=messages_per_task, change=+2),
            ],
            adjustment_type=appscaling.AdjustmentType.CHANGE_IN_CAPACITY,
            cooldown=Duration.minutes(2),
        )
