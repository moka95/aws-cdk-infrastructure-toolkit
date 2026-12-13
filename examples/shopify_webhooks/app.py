"""Shopify webhooks -> EventBridge -> fulfilment consumer. Uses synthetic placeholder values."""

from aws_cdk import App, Stack
from aws_cdk import aws_lambda as lambda_

from cdk_toolkit import (
    MonitoredFunction,
    NotificationTopic,
    ShopifyWebhookIngestion,
    add_guardrails,
    apply_standard_tags,
)

app = App()
stack = Stack(app, "ToolkitShopifyExample")
apply_standard_tags(stack, project="shop-demo", environment="sandbox", owner="platform-team")
add_guardrails(stack)

alerts = NotificationTopic(stack, "Alerts", email_addresses=["ops@example.com"])
ingestion = ShopifyWebhookIngestion(
    stack, "Shopify",
    allowed_topics=["orders/create", "orders/paid", "app/uninstalled"],
    allowed_shop_domains=["example-store.myshopify.com"],
    alarm_topic=alerts.topic,
)

# A downstream consumer. Replace the inline code with your own (idempotent) business logic.
consumer = MonitoredFunction(
    stack, "OrderConsumer",
    code=lambda_.Code.from_inline(
        "import json\n"
        "def handler(event, context):\n"
        "    print(json.dumps({'detail_type': event['detail-type'],\n"
        "                      'webhook_id': event['detail']['webhook_id']}))\n"),
    handler="index.handler",
    alarm_topic=alerts.topic,
)
ingestion.events.route_to_function(
    "OrdersToConsumer", ShopifyWebhookIngestion.pattern_for_topic("orders/create", "orders/paid"),
    consumer)
app.synth()
