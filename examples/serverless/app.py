"""Minimal example: private bucket, table and a monitored worker with scoped permissions."""

from pathlib import Path

from aws_cdk import Acknowledgment, App, CfnOutput, RemovalPolicy, Stack, Validations
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_

from cdk_toolkit import MonitoredFunction, SecureBucket, SecureTable

app = App()
stack = Stack(app, "ToolkitServerlessExample")
# Demo data can be deleted; the bucket must be emptied before stack deletion.
bucket = SecureBucket(stack, "Storage", removal_policy=RemovalPolicy.DESTROY)
table = SecureTable(stack, "Database", removal_policy=RemovalPolicy.DESTROY)
worker = MonitoredFunction(
    stack, "Worker",
    code=lambda_.Code.from_asset(str(Path(__file__).parent / "handler")),
    handler="index.handler",
    environment={"TABLE_NAME": table.table.table_name, "BUCKET_NAME": bucket.bucket.bucket_name},
)
table.table.grant(worker.function, "dynamodb:PutItem")
worker.function.add_to_role_policy(iam.PolicyStatement(
    actions=["s3:PutObject"], resources=[bucket.bucket.arn_for_objects("events/*")]))
# Reviewed cdk-nag findings for this demo (see docs/security.md).
Validations.of(bucket.bucket).acknowledge(Acknowledgment(
    id="AwsSolutions-S1", reason="Demo bucket with synthetic data; no access logging needed."))
Validations.of(worker.role).acknowledge(Acknowledgment(
    id=f"AwsSolutions-IAM5[Resource::<{stack.get_logical_id(bucket.bucket.node.default_child)}.Arn>/events/*]",
    reason="Demo worker can PutObject only within the events/* prefix of this bucket."))
CfnOutput(stack, "BucketName", value=bucket.bucket.bucket_name)
CfnOutput(stack, "FunctionName", value=worker.function.function_name)
app.synth()
