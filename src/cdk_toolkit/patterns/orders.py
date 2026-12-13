from __future__ import annotations

from aws_cdk import CfnOutput, Duration, RemovalPolicy
from aws_cdk import aws_apigatewayv2 as apigw
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_lambda_destinations as destinations
from aws_cdk import aws_sns as sns
from constructs import Construct

from .._validation import require_range
from ..api import SecureHttpApi
from ..compute import MonitoredFunction
from ..database import SecureTable
from ..events import EventBusWithArchive
from ..messaging import NotificationTopic, ResilientQueue
from ._assets import runtime_code

API_HANDLER = "toolkit_runtime.handlers.order_api.handler"
PROCESSOR_HANDLER = "toolkit_runtime.handlers.order_processor.handler"
EVENT_SOURCE = "toolkit.orders"


class RestaurantOrderPipeline(Construct):
    """Generic restaurant order intake and processing, independent of any POS vendor.

    Flow: client (POS, kiosk, online shop) -> IAM-authorized HTTP API -> validation ->
    SQS (with DLQ) -> processor Lambda (idempotent conditional write, partial batch failures)
    -> DynamoDB orders table -> ``order.received`` event on EventBridge -> kitchen notification
    topic. Status changes follow an explicit state machine with optimistic concurrency and emit
    ``order.status_changed`` events.

    Use opaque customer references; free text and metadata can still contain personal data.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        events_bus: EventBusWithArchive | None = None,
        alarm_topic: sns.ITopic | None = None,
        kitchen_topic: sns.ITopic | None = None,
        removal_policy: RemovalPolicy = RemovalPolicy.RETAIN,
        order_retention_days: int = 0,
        processor_concurrency: int = 5,
        throttling_rate_limit: int = 50,
        throttling_burst_limit: int = 100,
    ) -> None:
        require_range("order_retention_days", order_retention_days, 0, 3650)
        require_range("processor_concurrency", processor_concurrency, 2, 1000)
        super().__init__(scope, construct_id)

        self.events = events_bus or EventBusWithArchive(self, "Events", alarm_topic=alarm_topic)
        self.orders = SecureTable(self, "Orders", partition_key="pk",
                                  time_to_live_attribute="expires_at",
                                  removal_policy=removal_policy)
        self.outbox = SecureTable(self, "Outbox", partition_key="pk",
                                  removal_policy=removal_policy)
        self.queue = ResilientQueue(self, "Intake", visibility_timeout_seconds=180,
                                    max_receive_count=5, alarm_topic=alarm_topic)

        common_env = {
            "ORDERS_TABLE": self.orders.table.table_name,
            "EVENT_BUS_NAME": self.events.event_bus.event_bus_name,
            "OUTBOX_TABLE": self.outbox.table.table_name,
        }
        self.api_function = MonitoredFunction(
            self, "ApiHandler", code=runtime_code(), handler=API_HANDLER,
            description="Order API: validate, enqueue, read and update status",
            timeout_seconds=10, alarm_topic=alarm_topic,
            environment={**common_env, "ORDER_QUEUE_URL": self.queue.queue.queue_url},
        )
        self.processor = MonitoredFunction(
            self, "Processor", code=runtime_code(), handler=PROCESSOR_HANDLER,
            description="Atomically persists orders and durable outbox events",
            timeout_seconds=30, alarm_topic=alarm_topic,
            environment={**common_env, "ORDER_RETENTION_DAYS": str(order_retention_days)},
        )
        self.queue.add_consumer(self.processor, batch_size=10,
                                max_concurrency=processor_concurrency)

        api_fn = self.api_function.function
        self.queue.queue.grant_send_messages(api_fn)
        self.orders.table.grant(api_fn, "dynamodb:GetItem", "dynamodb:UpdateItem")
        self.outbox.table.grant(api_fn, "dynamodb:PutItem")
        proc_fn = self.processor.function
        self.orders.table.grant(proc_fn, "dynamodb:PutItem", "dynamodb:GetItem",
                                "dynamodb:UpdateItem")
        self.outbox.table.grant(proc_fn, "dynamodb:PutItem")
        self.events.event_bus.grant_put_events_to(proc_fn)

        self.outbox_dispatcher = MonitoredFunction(
            self, "OutboxDispatcher", code=runtime_code(),
            handler="toolkit_runtime.handlers.order_outbox.handler",
            timeout_seconds=60, alarm_topic=alarm_topic,
            environment=common_env,
        )
        dispatcher = self.outbox_dispatcher.function
        self.outbox.table.grant(dispatcher, "dynamodb:Scan", "dynamodb:DeleteItem")
        self.events.event_bus.grant_put_events_to(dispatcher)
        dispatcher.configure_async_invoke(
            retry_attempts=2, max_event_age=Duration.hours(1),
            on_failure=destinations.SqsDestination(self.events.dead_letter_queue))
        self.outbox_schedule = events.Rule(
            self, "OutboxSchedule", schedule=events.Schedule.rate(Duration.minutes(1)))
        self.outbox_schedule.add_target(targets.LambdaFunction(
            dispatcher, dead_letter_queue=self.events.dead_letter_queue,
            retry_attempts=2, max_event_age=Duration.hours(1)))
        # TransactWriteItems is authorized by the underlying PutItem/UpdateItem grants;
        # no separate dynamodb:TransactWriteItems IAM action exists.

        self.api = SecureHttpApi(self, "Api", throttling_rate_limit=throttling_rate_limit,
                                 throttling_burst_limit=throttling_burst_limit,
                                 alarm_topic=alarm_topic)
        self.api.add_lambda_route("/orders", [apigw.HttpMethod.POST], self.api_function)
        self.api.add_lambda_route("/locations/{location_id}/orders/{order_id}",
                                  [apigw.HttpMethod.GET], self.api_function)
        self.api.add_lambda_route("/locations/{location_id}/orders/{order_id}/status",
                                  [apigw.HttpMethod.POST], self.api_function)

        if kitchen_topic is None:
            self.kitchen_notifications = NotificationTopic(self, "KitchenNotifications",
                                                           display_name="New orders")
            kitchen_topic = self.kitchen_notifications.topic
        self.kitchen_topic = kitchen_topic
        self.events.route_to_topic(
            "NotifyKitchen",
            events.EventPattern(source=[EVENT_SOURCE], detail_type=["order.received"]),
            kitchen_topic,
            message=events.RuleTargetInput.from_object({
                "order_id": events.EventField.from_path("$.detail.order.order_id"),
                "location_id": events.EventField.from_path("$.detail.order.location_id"),
                "channel": events.EventField.from_path("$.detail.order.channel"),
                "total": events.EventField.from_path("$.detail.order.total"),
                "currency": events.EventField.from_path("$.detail.order.currency"),
            }),
            description="Notify the kitchen about new orders",
        )
        self.alarms = [*self.outbox_dispatcher.alarms, *self.api_function.alarms,
                       *self.processor.alarms, *self.queue.alarms,
                       *self.api.alarms, *self.events.alarms]
        CfnOutput(self, "OrderApiUrl", value=self.api.url,
                  description="IAM (SigV4) authenticated order API")
