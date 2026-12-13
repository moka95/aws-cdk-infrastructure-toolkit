import pytest
from aws_cdk import RemovalPolicy
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_ecs as ecs
from aws_cdk import aws_lambda as lambda_
from aws_cdk.assertions import Match, Template

from cdk_toolkit import (
    CostBudget,
    EventBusWithArchive,
    FargateWorkerService,
    GitHubOidcDeployRole,
    IdempotencyTable,
    ManagedSecret,
    MonitoredFunction,
    NotificationTopic,
    ResilientQueue,
    SecureBucket,
    SecureHttpApi,
    SecureTable,
    SecureVpc,
)

INLINE = lambda_.Code.from_inline("def handler(event, context):\n    return None\n")


def fn(stack, cid="Worker", **kwargs):
    return MonitoredFunction(stack, cid, code=INLINE, handler="index.handler", **kwargs)


# --- S3 -----------------------------------------------------------------------------------

def test_bucket_is_private_encrypted_versioned_and_tls_only(stack):
    SecureBucket(stack, "Storage")
    template = Template.from_stack(stack)
    template.has_resource_properties("AWS::S3::Bucket", {
        "VersioningConfiguration": {"Status": "Enabled"},
        "PublicAccessBlockConfiguration": {
            "BlockPublicAcls": True, "BlockPublicPolicy": True,
            "IgnorePublicAcls": True, "RestrictPublicBuckets": True},
        "BucketEncryption": {"ServerSideEncryptionConfiguration": [
            {"ServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]},
        "OwnershipControls": {"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]},
        "LifecycleConfiguration": {"Rules": Match.array_with([Match.object_like({
            "NoncurrentVersionExpiration": {"NoncurrentDays": 90},
            "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 7}})])},
    })
    template.has_resource_properties("AWS::S3::BucketPolicy", {"PolicyDocument": {
        "Statement": Match.array_with([
            Match.object_like({"Effect": "Deny",
                               "Condition": {"Bool": {"aws:SecureTransport": "false"}}}),
            Match.object_like({"Effect": "Deny",
                               "Condition": {"NumericLessThan": {"s3:TlsVersion": 1.2}}}),
        ])}})
    template.has_resource("AWS::S3::Bucket", {"DeletionPolicy": "Retain"})


def test_bucket_with_kms_key_uses_bucket_key(stack):
    from aws_cdk import aws_kms as kms

    SecureBucket(stack, "Storage", encryption_key=kms.Key(stack, "Key", enable_key_rotation=True))
    Template.from_stack(stack).has_resource_properties("AWS::S3::Bucket", {
        "BucketEncryption": {"ServerSideEncryptionConfiguration": [Match.object_like({
            "BucketKeyEnabled": True,
            "ServerSideEncryptionByDefault": Match.object_like({"SSEAlgorithm": "aws:kms"})})]}})


@pytest.mark.parametrize("kwargs", [{"noncurrent_version_expiration_days": 0},
                                    {"expiration_days": 0}])
def test_bucket_rejects_invalid_lifecycle(stack, kwargs):
    with pytest.raises(ValueError):
        SecureBucket(stack, "Storage", **kwargs)


# --- DynamoDB -----------------------------------------------------------------------------

def test_table_defaults(stack):
    SecureTable(stack, "Database")
    template = Template.from_stack(stack)
    template.has_resource_properties("AWS::DynamoDB::Table", {
        "BillingMode": "PAY_PER_REQUEST",
        "PointInTimeRecoverySpecification": {"PointInTimeRecoveryEnabled": True},
        "SSESpecification": {"SSEEnabled": True},
        "KeySchema": [{"AttributeName": "id", "KeyType": "HASH"}],
        "DeletionProtectionEnabled": True,
    })
    template.has_resource("AWS::DynamoDB::Table", {"DeletionPolicy": "Retain"})


def test_destroyable_table_has_no_deletion_protection(stack):
    SecureTable(stack, "Database", removal_policy=RemovalPolicy.DESTROY, sort_key="sk")
    Template.from_stack(stack).has_resource_properties("AWS::DynamoDB::Table", {
        "DeletionProtectionEnabled": False,
        "KeySchema": [{"AttributeName": "id", "KeyType": "HASH"},
                      {"AttributeName": "sk", "KeyType": "RANGE"}]})


def test_idempotency_table_schema_matches_runtime(stack):
    IdempotencyTable(stack, "Idempotency")
    Template.from_stack(stack).has_resource_properties("AWS::DynamoDB::Table", {
        "KeySchema": [{"AttributeName": "pk", "KeyType": "HASH"}],
        "TimeToLiveSpecification": {"AttributeName": "expires_at", "Enabled": True}})


@pytest.mark.parametrize("kwargs", [{"partition_key": " "}, {"sort_key": "id"},
                                    {"sort_key": ""}])
def test_table_rejects_invalid_keys(stack, kwargs):
    with pytest.raises(ValueError):
        SecureTable(stack, "Database", **kwargs)


# --- Lambda + CloudWatch --------------------------------------------------------------------

def test_function_defaults(stack):
    fn(stack)
    template = Template.from_stack(stack)
    template.has_resource_properties("AWS::Lambda::Function", {
        "Runtime": "python3.13", "Timeout": 30, "MemorySize": 256,
        "Architectures": ["arm64"], "TracingConfig": {"Mode": "Active"},
        "LoggingConfig": Match.object_like({"LogFormat": "JSON"})})
    template.has_resource_properties("AWS::Logs::LogGroup", {"RetentionInDays": 30})
    template.resource_count_is("AWS::CloudWatch::Alarm", 2)
    template.has_resource_properties("AWS::CloudWatch::Alarm", {
        "MetricName": "Errors", "Threshold": 1, "TreatMissingData": "notBreaching"})
    template.has_resource_properties("AWS::CloudWatch::Alarm", {"MetricName": "Throttles"})


def test_function_role_has_no_managed_policies(stack):
    fn(stack)
    roles = Template.from_stack(stack).find_resources("AWS::IAM::Role")
    assert len(roles) == 1
    assert "ManagedPolicyArns" not in next(iter(roles.values()))["Properties"]


def test_function_alarms_notify_topic(stack):
    topic = NotificationTopic(stack, "Alerts")
    fn(stack, alarm_topic=topic.topic, reserved_concurrent_executions=5)
    template = Template.from_stack(stack)
    template.has_resource_properties("AWS::Lambda::Function",
                                     {"ReservedConcurrentExecutions": 5})
    alarms = template.find_resources("AWS::CloudWatch::Alarm")
    assert all(a["Properties"].get("AlarmActions") for a in alarms.values())


@pytest.mark.parametrize("kwargs", [{"timeout_seconds": 0}, {"timeout_seconds": 901},
                                    {"memory_size": 64}, {"reserved_concurrent_executions": 0}])
def test_function_rejects_invalid_settings(stack, kwargs):
    with pytest.raises(ValueError):
        fn(stack, **kwargs)


# --- SNS ---------------------------------------------------------------------------------

def test_notification_topic_allows_aws_service_publishers(stack):
    NotificationTopic(stack, "Alerts", email_addresses=["ops@example.com"])
    template = Template.from_stack(stack)
    template.has_resource_properties("AWS::KMS::Key", {"EnableKeyRotation": True})
    template.has_resource_properties("AWS::SNS::Topic", {"KmsMasterKeyId": Match.any_value()})
    template.has_resource_properties("AWS::SNS::Subscription", {"Protocol": "email"})
    template.has_resource_properties("AWS::SNS::TopicPolicy", {"PolicyDocument": {
        "Statement": Match.array_with([
            Match.object_like({"Effect": "Deny",
                               "Condition": {"Bool": {"aws:SecureTransport": "false"}}}),
            Match.object_like({"Action": "sns:Publish", "Principal": {"Service": [
                "cloudwatch.amazonaws.com", "budgets.amazonaws.com"]}}),
        ])}})


def test_notification_topic_rejects_bad_email(stack):
    with pytest.raises(ValueError):
        NotificationTopic(stack, "Alerts", email_addresses=["not-an-email"])


# --- SQS ---------------------------------------------------------------------------------

def test_queue_has_dlq_encryption_and_alarms(stack):
    ResilientQueue(stack, "Jobs", max_receive_count=3)
    template = Template.from_stack(stack)
    template.resource_count_is("AWS::SQS::Queue", 2)
    template.has_resource_properties("AWS::SQS::Queue", {
        "SqsManagedSseEnabled": True,
        "RedrivePolicy": {"maxReceiveCount": 3, "deadLetterTargetArn": Match.any_value()},
        "ReceiveMessageWaitTimeSeconds": 20})
    template.has_resource_properties("AWS::SQS::QueuePolicy", {"PolicyDocument": {
        "Statement": [Match.object_like({"Effect": "Deny"})]}})
    template.has_resource_properties("AWS::CloudWatch::Alarm", {
        "MetricName": "ApproximateNumberOfMessagesVisible", "Threshold": 1})
    template.has_resource_properties("AWS::CloudWatch::Alarm", {
        "MetricName": "ApproximateAgeOfOldestMessage"})


def test_queue_consumer_reports_batch_item_failures(stack):
    queue = ResilientQueue(stack, "Jobs", visibility_timeout_seconds=180)
    queue.add_consumer(fn(stack, timeout_seconds=30), batch_size=5, max_concurrency=2)
    Template.from_stack(stack).has_resource_properties("AWS::Lambda::EventSourceMapping", {
        "BatchSize": 5, "FunctionResponseTypes": ["ReportBatchItemFailures"],
        "ScalingConfig": {"MaximumConcurrency": 2}})


def test_queue_rejects_visibility_timeout_shorter_than_six_function_timeouts(stack):
    queue = ResilientQueue(stack, "Jobs", visibility_timeout_seconds=60)
    with pytest.raises(ValueError, match="6x"):
        queue.add_consumer(fn(stack, timeout_seconds=30))


def test_fifo_queue(stack):
    ResilientQueue(stack, "Jobs", fifo=True)
    template = Template.from_stack(stack)
    queues = template.find_resources("AWS::SQS::Queue")
    assert all(q["Properties"].get("FifoQueue") for q in queues.values())


def test_queue_rejects_dlq_retention_shorter_than_queue(stack):
    with pytest.raises(ValueError):
        ResilientQueue(stack, "Jobs", retention_days=14, dlq_retention_days=4)


# --- EventBridge -------------------------------------------------------------------------

def test_event_bus_archive_and_target_dlq(stack):
    from aws_cdk import aws_events as events

    bus = EventBusWithArchive(stack, "Events", archive_retention_days=7)
    bus.route_to_function("Rule", events.EventPattern(source=["demo"]), fn(stack))
    template = Template.from_stack(stack)
    template.has_resource_properties("AWS::Events::Archive", {"RetentionDays": 7})
    template.has_resource_properties("AWS::Events::Rule", {"Targets": [Match.object_like({
        "DeadLetterConfig": {"Arn": Match.any_value()},
        "RetryPolicy": {"MaximumRetryAttempts": 8, "MaximumEventAgeInSeconds": 21600}})]})


def test_event_bus_without_archive(stack):
    EventBusWithArchive(stack, "Events", archive_retention_days=0)
    Template.from_stack(stack).resource_count_is("AWS::Events::Archive", 0)


# --- API Gateway -------------------------------------------------------------------------

def test_http_api_iam_auth_throttling_and_access_logs(stack):
    from aws_cdk import aws_apigatewayv2 as apigw

    api = SecureHttpApi(stack, "Api", throttling_rate_limit=10, throttling_burst_limit=20)
    api.add_lambda_route("/items", [apigw.HttpMethod.GET], fn(stack))
    template = Template.from_stack(stack)
    template.has_resource_properties("AWS::ApiGatewayV2::Route", {
        "RouteKey": "GET /items", "AuthorizationType": "AWS_IAM"})
    template.has_resource_properties("AWS::ApiGatewayV2::Stage", {
        "StageName": "$default", "AutoDeploy": True,
        "DefaultRouteSettings": {"ThrottlingRateLimit": 10, "ThrottlingBurstLimit": 20},
        "AccessLogSettings": {"DestinationArn": Match.any_value(),
                              "Format": Match.string_like_regexp("requestId")}})


def test_http_api_unauthenticated_route_requires_reason(stack):
    from aws_cdk import aws_apigatewayv2 as apigw

    api = SecureHttpApi(stack, "Api")
    with pytest.raises(ValueError, match="unauthenticated_reason"):
        api.add_lambda_route("/hook", [apigw.HttpMethod.POST], fn(stack), authorization="none")
    with pytest.raises(ValueError):
        api.add_lambda_route("/hook", [apigw.HttpMethod.POST], fn(stack, "Other"),
                             authorization="api-key")


# --- Secrets Manager ---------------------------------------------------------------------

def test_managed_secret_generates_value_and_is_retained(stack):
    secret = ManagedSecret(stack, "Token", description="demo")
    reader = fn(stack)
    secret.grant_read(reader.function)
    template = Template.from_stack(stack)
    template.has_resource_properties("AWS::SecretsManager::Secret", {
        "GenerateSecretString": Match.object_like({"PasswordLength": 48})})
    template.has_resource("AWS::SecretsManager::Secret", {"DeletionPolicy": "Retain"})
    template.has_resource_properties("AWS::IAM::Policy", {"PolicyDocument": {"Statement":
        Match.array_with([Match.object_like({"Action": Match.array_with(
            ["secretsmanager:GetSecretValue"])})])}})


# --- VPC / ECS ---------------------------------------------------------------------------

def test_vpc_flow_logs_endpoints_and_nat(stack):
    SecureVpc(stack, "Network", nat_gateways=1)
    template = Template.from_stack(stack)
    template.resource_count_is("AWS::EC2::NatGateway", 1)
    template.has_resource_properties("AWS::EC2::FlowLog", {"TrafficType": "ALL"})
    template.resource_count_is("AWS::EC2::VPCEndpoint", 2)


def test_vpc_without_nat_uses_isolated_subnets(stack):
    SecureVpc(stack, "Network", nat_gateways=0,
              interface_endpoints=[ec2.InterfaceVpcEndpointAwsService.SECRETS_MANAGER])
    template = Template.from_stack(stack)
    template.resource_count_is("AWS::EC2::NatGateway", 0)
    template.resource_count_is("AWS::EC2::InternetGateway", 0)
    template.resource_count_is("AWS::EC2::VPCEndpoint", 3)


def test_vpc_rejects_more_nat_gateways_than_azs(stack):
    with pytest.raises(ValueError):
        SecureVpc(stack, "Network", max_azs=1, nat_gateways=2)


def test_fargate_worker_is_private_and_hardened(stack):
    network = SecureVpc(stack, "Network")
    queue = ResilientQueue(stack, "Jobs")
    worker = FargateWorkerService(
        stack, "Worker", vpc=network.vpc,
        image=ecs.ContainerImage.from_registry("public.ecr.aws/docker/library/python:3.12-slim"))
    worker.scale_on_queue(queue.queue, max_tasks=3)
    template = Template.from_stack(stack)
    template.has_resource_properties("AWS::ECS::Service", {
        "NetworkConfiguration": {"AwsvpcConfiguration": Match.object_like(
            {"AssignPublicIp": "DISABLED"})},
        "DeploymentConfiguration": Match.object_like({
            "DeploymentCircuitBreaker": {"Enable": True, "Rollback": True}}),
        "EnableExecuteCommand": False})
    template.has_resource_properties("AWS::ECS::TaskDefinition", {"ContainerDefinitions": [
        Match.object_like({"ReadonlyRootFilesystem": True, "Privileged": False})]})
    template.has_resource_properties("AWS::ApplicationAutoScaling::ScalableTarget", {
        "MinCapacity": 0, "MaxCapacity": 3})
    sgs = template.find_resources("AWS::EC2::SecurityGroup")
    worker_sg = [s for k, s in sgs.items() if "Worker" in k]
    assert worker_sg and "SecurityGroupIngress" not in worker_sg[0]["Properties"]


@pytest.mark.parametrize("cpu,memory", [(256, 4096), (300, 512)])
def test_fargate_rejects_invalid_sizes(stack, cpu, memory):
    network = SecureVpc(stack, "Network")
    with pytest.raises(ValueError):
        FargateWorkerService(stack, "Worker", vpc=network.vpc, cpu=cpu, memory_limit_mib=memory,
                             image=ecs.ContainerImage.from_registry("example/image"))


# --- IAM ---------------------------------------------------------------------------------

def test_github_oidc_role_trust_is_scoped(stack):
    role = GitHubOidcDeployRole(stack, "Deploy", repository="example-org/example-repo",
                                branches=["main"], environments=["prod"])
    template = Template.from_stack(stack)
    template.has_resource_properties("AWS::IAM::OIDCProvider", {
        "Url": "https://token.actions.githubusercontent.com",
        "ClientIdList": ["sts.amazonaws.com"]})
    template.has_resource_properties("AWS::IAM::Role", {
        "MaxSessionDuration": 3600,
        "AssumeRolePolicyDocument": {"Statement": [Match.object_like({
            "Action": "sts:AssumeRoleWithWebIdentity",
            "Condition": {
                "StringEquals": {"token.actions.githubusercontent.com:aud": "sts.amazonaws.com"},
                "ForAnyValue:StringEquals": {"token.actions.githubusercontent.com:sub": [
                    "repo:example-org/example-repo:ref:refs/heads/main",
                    "repo:example-org/example-repo:environment:prod"]}}})]}})
    assert role.subjects[0].endswith("refs/heads/main")


def test_github_oidc_role_can_reuse_existing_provider(stack):
    GitHubOidcDeployRole(stack, "Deploy", repository="example-org/example-repo",
                         oidc_provider_arn="arn:aws:iam::123456789012:oidc-provider/"
                                           "token.actions.githubusercontent.com")
    Template.from_stack(stack).resource_count_is("AWS::IAM::OIDCProvider", 0)


@pytest.mark.parametrize("kwargs", [
    {"repository": "example-org/*"},
    {"repository": "no-slash"},
    {"repository": "a/b", "branches": ["*"]},
    {"repository": "a/b", "branches": [], "environments": []},
    {"repository": "a/b", "cdk_qualifier": "Bad!"},
    {"repository": "a/b", "max_session_hours": 13},
])
def test_github_oidc_role_rejects_unsafe_input(stack, kwargs):
    with pytest.raises(ValueError):
        GitHubOidcDeployRole(stack, "Deploy", **kwargs)


# --- Budgets -----------------------------------------------------------------------------

def test_cost_budget(stack):
    topic = NotificationTopic(stack, "Alerts")
    CostBudget(stack, "Budget", monthly_limit_usd=25, email_addresses=["ops@example.com"],
               topic=topic.topic)
    template = Template.from_stack(stack)
    template.has_resource_properties("AWS::Budgets::Budget", {
        "Budget": {"BudgetType": "COST", "TimeUnit": "MONTHLY",
                   "BudgetLimit": {"Amount": 25, "Unit": "USD"}}})
    budget = next(iter(template.find_resources("AWS::Budgets::Budget").values()))
    notifications = budget["Properties"]["NotificationsWithSubscribers"]
    assert [n["Notification"]["Threshold"] for n in notifications] == [50, 80, 100, 100]
    assert notifications[-1]["Notification"]["NotificationType"] == "FORECASTED"
    assert {s["SubscriptionType"] for s in notifications[0]["Subscribers"]} == {"EMAIL", "SNS"}


@pytest.mark.parametrize("kwargs", [
    {"monthly_limit_usd": 0, "email_addresses": ["a@example.com"]},
    {"monthly_limit_usd": 10},
    {"monthly_limit_usd": 10, "email_addresses": ["bad"]},
    {"monthly_limit_usd": 10, "email_addresses": [f"u{i}@example.com" for i in range(11)]},
    {"monthly_limit_usd": 10, "email_addresses": ["a@example.com"],
     "actual_thresholds_percent": [10, 20, 30, 40, 50]},
])
def test_cost_budget_rejects_invalid_input(stack, kwargs):
    with pytest.raises(ValueError):
        CostBudget(stack, "Budget", **kwargs)


def test_eventbridge_sns_key_grant_has_no_unsupported_source_conditions(stack):
    topic = NotificationTopic(stack, "Alerts")
    bus = EventBusWithArchive(stack, "Events")
    from aws_cdk import aws_events as events

    bus.route_to_topic("Notify", events.EventPattern(source=["test"]), topic.topic)
    template = Template.from_stack(stack).to_json()
    statements = [st for resource in template["Resources"].values()
                  if resource["Type"] == "AWS::KMS::Key"
                  for st in resource["Properties"]["KeyPolicy"]["Statement"]
                  if st.get("Principal", {}).get("Service") == "events.amazonaws.com"]
    assert statements == []  # No broadly trusted EventBridge service principal on the key.
    roles = [r for r in template["Resources"].values() if r["Type"] == "AWS::IAM::Role"]
    publisher = next(r for r in roles if r["Properties"]["AssumeRolePolicyDocument"]["Statement"][0]
                     .get("Principal", {}).get("Service") == "events.amazonaws.com")
    trust = publisher["Properties"]["AssumeRolePolicyDocument"]["Statement"][0]
    assert "aws:SourceArn" in trust["Condition"]["ArnLike"]
    assert "aws:SourceAccount" in trust["Condition"]["StringEquals"]
    rules = [r for r in template["Resources"].values() if r["Type"] == "AWS::Events::Rule"]
    assert all(t.get("RoleArn") for r in rules for t in r["Properties"]["Targets"])
    topic_statements = [st for r in template["Resources"].values()
                        if r["Type"] == "AWS::SNS::TopicPolicy"
                        for st in r["Properties"]["PolicyDocument"]["Statement"]]
    assert not any(isinstance(st.get("Principal"), dict) and
                   st["Principal"].get("Service") == "events.amazonaws.com"
                   for st in topic_statements)


def test_eventbridge_lambda_target_has_async_failure_destination(stack):
    from aws_cdk import aws_events as events

    bus = EventBusWithArchive(stack, "Events")
    consumer = fn(stack)
    bus.route_to_function("One", events.EventPattern(source=["one"]), consumer)
    bus.route_to_function("Two", events.EventPattern(source=["two"]), consumer)
    template = Template.from_stack(stack)
    template.resource_count_is("AWS::Lambda::EventInvokeConfig", 1)
    template.has_resource_properties("AWS::Lambda::EventInvokeConfig", {
        "MaximumRetryAttempts": 2,
        "DestinationConfig": {"OnFailure": {"Destination": Match.any_value()}}})


def test_queue_visibility_validation_includes_batching_window(stack):
    queue = ResilientQueue(stack, "Jobs", visibility_timeout_seconds=180)
    with pytest.raises(ValueError, match="visibility"):
        queue.add_consumer(fn(stack), max_batching_window_seconds=1)


@pytest.mark.parametrize("fifo,batch,window", [(False, 11, 0), (True, 10, 1), (False, 10, -1)])
def test_invalid_queue_batch_settings_are_rejected(stack, fifo, batch, window):
    queue = ResilientQueue(stack, "Jobs", fifo=fifo, visibility_timeout_seconds=1000)
    with pytest.raises(ValueError):
        queue.add_consumer(fn(stack), batch_size=batch, max_batching_window_seconds=window)


@pytest.mark.parametrize("kwargs", [{"forecast_threshold_percent": 0},
                                    {"actual_thresholds_percent": [],
                                     "forecast_threshold_percent": None}])
def test_budget_rejects_silent_notification_configuration(stack, kwargs):
    with pytest.raises(ValueError):
        CostBudget(stack, "Budget", monthly_limit_usd=25, email_addresses=["ops@example.com"],
                   **kwargs)


def test_queue_and_event_archive_data_are_retained_by_default(stack):
    ResilientQueue(stack, "Queue")
    EventBusWithArchive(stack, "Events")
    template = Template.from_stack(stack)
    for kind in ("AWS::SQS::Queue", "AWS::Events::Archive", "AWS::Events::EventBus"):
        resources = template.find_resources(kind)
        assert resources
        assert all(r["DeletionPolicy"] == r["UpdateReplacePolicy"] == "Retain"
                   for r in resources.values())


def test_queue_retention_can_be_explicitly_disabled(stack):
    ResilientQueue(stack, "Queue", removal_policy=RemovalPolicy.DESTROY)
    resources = Template.from_stack(stack).find_resources("AWS::SQS::Queue")
    assert all(r["DeletionPolicy"] == "Delete" for r in resources.values())


def test_fargate_queue_scaling_accepts_minimum_backlog_threshold(stack):
    network = SecureVpc(stack, "Network")
    queue = ResilientQueue(stack, "Jobs")
    worker = FargateWorkerService(stack, "Worker", vpc=network.vpc,
                                 image=ecs.ContainerImage.from_registry("example/worker"))
    worker.scale_on_queue(queue.queue, messages_per_task=1)
    template = Template.from_stack(stack)
    template.has_resource_properties("AWS::ApplicationAutoScaling::ScalingPolicy", {
        "PolicyType": "StepScaling"})
