"""Queue-driven Fargate worker in a private VPC, plus a GitHub OIDC deploy role.

NAT gateways and interface endpoints are billed hourly; this example uses one NAT gateway.
"""

from aws_cdk import Acknowledgment, App, Stack, Validations
from aws_cdk import aws_ecs as ecs

from cdk_toolkit import (
    FargateWorkerService,
    GitHubOidcDeployRole,
    ManagedSecret,
    ResilientQueue,
    SecureVpc,
    add_guardrails,
)

app = App()
stack = Stack(app, "ToolkitFargateExample")
add_guardrails(stack)

network = SecureVpc(stack, "Network", max_azs=2, nat_gateways=1)
jobs = ResilientQueue(stack, "Jobs", visibility_timeout_seconds=300)
api_token = ManagedSecret(stack, "ApiToken", description="Synthetic third-party API token")
worker = FargateWorkerService(
    stack, "Worker",
    vpc=network.vpc,
    image=ecs.ContainerImage.from_registry("public.ecr.aws/docker/library/python:3.12-slim"),
    command=["python", "-c", "print('replace with your worker image')"],
    environment={"QUEUE_URL": jobs.queue.queue_url},
    secrets={"API_TOKEN": ecs.Secret.from_secrets_manager(api_token.secret)},
    desired_count=0,
)
Validations.of(worker.task_definition).acknowledge(Acknowledgment(
    id="AwsSolutions-ECS2", reason="Only the non-secret queue URL is passed as an environment "
                                   "variable; secrets are injected from Secrets Manager."))
worker.scale_on_queue(jobs.queue, min_tasks=0, max_tasks=3)

GitHubOidcDeployRole(stack, "Deploy", repository="example-org/example-repo",
                     environments=["sandbox"], branches=["main"])
app.synth()
