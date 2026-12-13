"""Generic restaurant order pipeline with cost budget. Uses synthetic placeholder values."""

from aws_cdk import App, Stack

from cdk_toolkit import (
    CostBudget,
    NotificationTopic,
    RestaurantOrderPipeline,
    add_guardrails,
    apply_standard_tags,
)

app = App()
stack = Stack(app, "ToolkitRestaurantExample")
apply_standard_tags(stack, project="restaurant-demo", environment="sandbox",
                    owner="platform-team")
add_guardrails(stack)

alerts = NotificationTopic(stack, "Alerts", email_addresses=["ops@example.com"])
RestaurantOrderPipeline(stack, "Orders", alarm_topic=alerts.topic, order_retention_days=365)
CostBudget(stack, "Budget", monthly_limit_usd=25, topic=alerts.topic)
app.synth()
