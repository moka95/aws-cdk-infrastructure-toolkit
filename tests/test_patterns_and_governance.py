import os
import runpy
from pathlib import Path

import pytest
from aws_cdk import (
    Acknowledgment,
    App,
    Aspects,
    RemovalPolicy,
    Stack,
    Validations,
)
from aws_cdk import aws_s3 as s3
from aws_cdk.assertions import Annotations, Match, Template

from cdk_toolkit import (
    RestaurantOrderPipeline,
    SecureTable,
    SecureVpc,
    ShopifyWebhookIngestion,
    add_cdk_nag,
    add_guardrails,
    apply_standard_tags,
)
from cdk_toolkit.governance import ProductionSafetyAspect

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = sorted(p.parent.name for p in (ROOT / "examples").glob("*/app.py"))


def test_shopify_pattern_wiring(stack):
    ShopifyWebhookIngestion(stack, "Shopify", allowed_topics=["orders/create"],
                            allowed_shop_domains=["Example-Store.myshopify.com"])
    template = Template.from_stack(stack)
    template.has_resource_properties("AWS::ApiGatewayV2::Route", {
        "RouteKey": "POST /webhooks/shopify", "AuthorizationType": "NONE"})
    template.has_resource_properties("AWS::Lambda::Function", {
        "Handler": "toolkit_runtime.handlers.shopify_webhook.handler",
        "Timeout": 8,
        "ReservedConcurrentExecutions": 20,
        "Environment": {"Variables": Match.object_like({
            "ALLOWED_TOPICS": "orders/create",
            "ALLOWED_SHOP_DOMAINS": "example-store.myshopify.com",
            "SIGNING_SECRET_ARN": Match.any_value()})}})
    template.has_resource_properties("AWS::DynamoDB::Table", {
        "TimeToLiveSpecification": {"AttributeName": "expires_at", "Enabled": True}})
    template.has_resource_properties("AWS::Events::EventBus", {})
    # The function may read the secret and put events, but has no broad DynamoDB/S3 access.
    policies = template.find_resources("AWS::IAM::Policy")
    actions = {a for p in policies.values() for st in p["Properties"]["PolicyDocument"]
               ["Statement"] for a in (st["Action"] if isinstance(st["Action"], list)
                                       else [st["Action"]])}
    assert "events:PutEvents" in actions
    assert "secretsmanager:GetSecretValue" in actions
    assert not any(a.endswith(":*") for a in actions)


def test_shopify_pattern_rejects_non_shopify_domains(stack):
    with pytest.raises(ValueError):
        ShopifyWebhookIngestion(stack, "Shopify", allowed_shop_domains=["evil.example.com"])


def test_shopify_topic_pattern():
    pattern = ShopifyWebhookIngestion.pattern_for_topic("orders/create")
    assert pattern.detail_type == ["shopify.orders/create"]
    assert pattern.source == ["toolkit.shopify"]


def test_order_pipeline_wiring(stack):
    RestaurantOrderPipeline(stack, "Orders", order_retention_days=30)
    template = Template.from_stack(stack)
    for route in ["POST /orders", "GET /locations/{location_id}/orders/{order_id}",
                  "POST /locations/{location_id}/orders/{order_id}/status"]:
        template.has_resource_properties("AWS::ApiGatewayV2::Route", {
            "RouteKey": route, "AuthorizationType": "AWS_IAM"})
    template.has_resource_properties("AWS::Lambda::EventSourceMapping", {
        "FunctionResponseTypes": ["ReportBatchItemFailures"]})
    template.has_resource_properties("AWS::Lambda::Function", {
        "Handler": "toolkit_runtime.handlers.order_processor.handler",
        "Environment": {"Variables": Match.object_like({"ORDER_RETENTION_DAYS": "30"})}})
    template.has_resource_properties("AWS::Events::Rule", {
        "EventPattern": {"source": ["toolkit.orders"], "detail-type": ["order.received"]}})
    template.has_resource("AWS::DynamoDB::Table", {"DeletionPolicy": "Retain"})


def test_lambda_asset_contains_runtime_package():
    from cdk_toolkit.patterns._assets import ASSET_DIR

    package = ASSET_DIR / "toolkit_runtime"
    for module in ["shopify.py", "idempotency.py", "orders.py", "handlers/shopify_webhook.py",
                   "handlers/order_api.py", "handlers/order_processor.py"]:
        assert (package / module).is_file(), module


# --- governance --------------------------------------------------------------------------

def test_standard_tags_are_applied(stack):
    apply_standard_tags(stack, project="demo", environment="dev", owner="team",
                        cost_center="cc-1")
    SecureTable(stack, "Table")
    table = next(iter(Template.from_stack(stack).find_resources("AWS::DynamoDB::Table").values()))
    tags = {t["Key"]: t["Value"] for t in table["Properties"]["Tags"]}
    assert tags == {"Project": "demo", "Environment": "dev", "Owner": "team",
                    "ManagedBy": "aws-cdk", "CostCenter": "cc-1"}


def test_standard_tags_reject_invalid_values(stack):
    with pytest.raises(ValueError):
        apply_standard_tags(stack, project="", environment="dev", owner="team")


def test_production_safety_blocks_destroyable_data(stack):
    SecureTable(stack, "Table", removal_policy=RemovalPolicy.DESTROY)
    Aspects.of(stack).add(ProductionSafetyAspect())
    Annotations.from_stack(stack).has_error("*", Match.string_like_regexp("would be deleted"))


def test_production_safety_allows_retained_data(stack):
    SecureTable(stack, "Table")
    add_guardrails(stack, production=True)
    errors = Annotations.from_stack(stack).find_error("*", Match.any_value())
    assert errors == []


def test_cost_awareness_warns_about_nat_gateways(stack):
    SecureVpc(stack, "Network", nat_gateways=1)
    add_guardrails(stack)
    Annotations.from_stack(stack).has_warning("*", Match.string_like_regexp("billed hourly"))


# --- cdk-nag -----------------------------------------------------------------------------

def test_cdk_nag_detects_violations():
    """Guards against the nag check silently not running."""
    app = App()
    stack = Stack(app, "Insecure")
    s3.Bucket(stack, "Plain")
    add_cdk_nag(app)
    with pytest.raises(Exception, match="ValidationFailed"):
        app.synth()


def test_cdk_nag_acknowledgement_is_respected():
    app = App()
    stack = Stack(app, "Reviewed")
    table = SecureTable(stack, "Table")
    Validations.of(table).acknowledge(Acknowledgment(id="AwsSolutions-DDB3", reason="test"))
    add_cdk_nag(app)
    app.synth()


@pytest.mark.parametrize("example", EXAMPLES)
def test_examples_synthesize_and_pass_cdk_nag(example, monkeypatch):
    import aws_cdk

    assemblies = []
    original_synth = aws_cdk.App.synth

    def synth_with_nag(self, *args, **kwargs):
        add_cdk_nag(self)
        assembly = original_synth(self, *args, **kwargs)
        assemblies.append(assembly)
        return assembly

    monkeypatch.setattr(aws_cdk.App, "synth", synth_with_nag)
    runpy.run_path(str(ROOT / "examples" / example / "app.py"), run_name="__main__")
    assert len(assemblies) == 1
    templates = list(Path(assemblies[0].directory).glob("*.template.json"))
    assert templates, f"{example} produced no CloudFormation template"
    assert os.path.getsize(templates[0]) > 500


def test_production_safety_checks_update_replacement_policy(stack):
    from aws_cdk import CfnDeletionPolicy

    table = SecureTable(stack, "Table")
    table.table.node.default_child.cfn_options.update_replace_policy = CfnDeletionPolicy.DELETE
    add_guardrails(stack, production=True)
    Annotations.from_stack(stack).has_error("*", Match.string_like_regexp("on replacement"))


def test_outbox_is_retained_durable_scheduled_and_uses_scoped_permissions(stack):
    RestaurantOrderPipeline(stack, "Orders")
    template = Template.from_stack(stack)
    template.has_resource_properties("AWS::Events::Rule", {"ScheduleExpression": "rate(1 minute)"})
    tables = template.find_resources("AWS::DynamoDB::Table")
    assert len(tables) == 2
    assert all(t["DeletionPolicy"] == "Retain" for t in tables.values())
    outbox = next(t for name, t in tables.items() if "Outbox" in name)
    assert "TimeToLiveSpecification" not in outbox["Properties"]
    policies = template.find_resources("AWS::IAM::Policy")
    api_policy = next(p for name, p in policies.items() if "ApiHandler" in name)
    statements = api_policy["Properties"]["PolicyDocument"]["Statement"]
    actions = {a for st in statements for a in
               (st["Action"] if isinstance(st["Action"], list) else [st["Action"]])}
    assert "events:PutEvents" not in actions
    assert "dynamodb:DeleteItem" not in actions
    assert {"dynamodb:GetItem", "dynamodb:UpdateItem", "dynamodb:PutItem"} <= actions
    processor_policy = next(p for name, p in policies.items() if "Processor" in name)
    proc_actions = {a for st in processor_policy["Properties"]["PolicyDocument"]["Statement"]
                    for a in (st["Action"] if isinstance(st["Action"], list) else [st["Action"]])}
    assert "dynamodb:UpdateItem" in proc_actions  # Required for legacy outbox recovery.
    assert "dynamodb:DeleteItem" not in proc_actions


@pytest.mark.parametrize("topic", ["orders", "orders/create\n", "bad,orders/create"])
def test_shopify_pattern_rejects_invalid_allowlisted_topics(stack, topic):
    with pytest.raises(ValueError, match="topic"):
        ShopifyWebhookIngestion(stack, "Shopify", allowed_topics=[topic])
