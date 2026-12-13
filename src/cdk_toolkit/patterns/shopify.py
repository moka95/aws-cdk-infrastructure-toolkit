from __future__ import annotations

from collections.abc import Sequence

from aws_cdk import CfnOutput, RemovalPolicy, Stack
from aws_cdk import aws_apigatewayv2 as apigw
from aws_cdk import aws_events as events
from aws_cdk import aws_iam as iam
from aws_cdk import aws_secretsmanager as secretsmanager
from aws_cdk import aws_sns as sns
from constructs import Construct

from .._nag import acknowledge
from .._validation import require_range
from ..api import SecureHttpApi
from ..compute import MonitoredFunction
from ..database import IdempotencyTable
from ..events import EventBusWithArchive
from ..lambda_assets.toolkit_runtime.shopify import _SHOP_DOMAIN, _TOPIC
from ..secrets import ManagedSecret
from ..storage import SecureBucket
from ._assets import runtime_code

HANDLER = "toolkit_runtime.handlers.shopify_webhook.handler"


class ShopifyWebhookIngestion(Construct):
    """Authenticated, idempotent Shopify webhook endpoint that publishes to EventBridge.

    Flow: Shopify -> HTTP API ``POST /webhooks/shopify`` -> Lambda that verifies the HMAC over
    the raw body (constant time, supports secret rotation), validates headers, enforces optional
    shop/topic allowlists, de-duplicates by webhook ID, and publishes ``shopify.<topic>`` events
    (source ``toolkit.shopify``). Payloads larger than 200 KiB are stored in S3 and referenced
    (claim-check pattern). Measure AWS call latency against Shopify's delivery timeout.

    Consumers subscribe with ``event_bus.route_to_function(...)`` on ``self.events``.
    Shopify may still deliver an event more than once; downstream consumers must be idempotent.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        signing_secret: secretsmanager.ISecret | None = None,
        events_bus: EventBusWithArchive | None = None,
        allowed_topics: Sequence[str] = (),
        allowed_shop_domains: Sequence[str] = (),
        alarm_topic: sns.ITopic | None = None,
        reserved_concurrency: int | None = 20,
        throttling_rate_limit: int = 50,
        throttling_burst_limit: int = 100,
        payload_retention_days: int = 30,
        deduplicate_payloads: bool = False,
    ) -> None:
        require_range("payload_retention_days", payload_retention_days, 1, 3650)
        for domain in allowed_shop_domains:
            if not _SHOP_DOMAIN.fullmatch(domain.lower()):
                raise ValueError(f"shop domains must end with .myshopify.com: {domain!r}")
        for topic in allowed_topics:
            if len(topic) > 128 or not _TOPIC.fullmatch(topic):
                raise ValueError(f"invalid Shopify webhook topic: {topic!r}")
        super().__init__(scope, construct_id)

        if signing_secret is None:
            self.managed_secret = ManagedSecret(
                self, "SigningSecret",
                description="Shopify app client secret used to verify webhook HMACs. "
                            "Replace the generated placeholder after deployment.")
            signing_secret = self.managed_secret.secret
        self.signing_secret = signing_secret
        self.events = events_bus or EventBusWithArchive(self, "Events", alarm_topic=alarm_topic)
        self.idempotency = IdempotencyTable(self, "Idempotency")
        self.payloads = SecureBucket(self, "LargePayloads", removal_policy=RemovalPolicy.RETAIN,
                                     expiration_days=payload_retention_days,
                                     noncurrent_version_expiration_days=1)

        self.receiver = MonitoredFunction(
            self, "Receiver",
            code=runtime_code(),
            handler=HANDLER,
            description="Verifies and enqueues Shopify webhooks",
            memory_size=256,
            timeout_seconds=8,
            reserved_concurrent_executions=reserved_concurrency,
            alarm_topic=alarm_topic,
            environment={
                "SIGNING_SECRET_ARN": signing_secret.secret_arn,
                "IDEMPOTENCY_TABLE": self.idempotency.table.table_name,
                "EVENT_BUS_NAME": self.events.event_bus.event_bus_name,
                "PAYLOAD_BUCKET": self.payloads.bucket.bucket_name,
                "DEDUPLICATE_PAYLOADS": str(deduplicate_payloads).lower(),
                "ALLOWED_TOPICS": ",".join(allowed_topics),
                "ALLOWED_SHOP_DOMAINS": ",".join(d.lower() for d in allowed_shop_domains),
            },
        )
        fn = self.receiver.function
        signing_secret.grant_read(fn)
        self.idempotency.table.grant(fn, "dynamodb:GetItem", "dynamodb:PutItem",
                                     "dynamodb:UpdateItem", "dynamodb:DeleteItem")
        self.events.event_bus.grant_put_events_to(fn)
        fn.add_to_role_policy(iam.PolicyStatement(
            actions=["s3:PutObject"],
            resources=[self.payloads.bucket.arn_for_objects("shopify/*")]))

        self.api = SecureHttpApi(
            self, "Api",
            throttling_rate_limit=throttling_rate_limit,
            throttling_burst_limit=throttling_burst_limit,
            alarm_topic=alarm_topic,
        )
        # Shopify cannot sign requests with SigV4; the Lambda authenticates via HMAC instead.
        self.api.add_lambda_route(
            "/webhooks/shopify", [apigw.HttpMethod.POST], self.receiver,
            authorization="none", integration_timeout_seconds=10,
            unauthenticated_reason="Shopify cannot sign SigV4 requests; the Lambda verifies the "
                                   "X-Shopify-Hmac-Sha256 signature before processing.")
        acknowledge(self.payloads.bucket, "AwsSolutions-S1",
                    "Short-lived claim-check payloads written only by the receiver role; enable "
                    "CloudTrail S3 data events if object-level auditing is required.")
        bucket_id = Stack.of(self).get_logical_id(self.payloads.bucket.node.default_child)
        acknowledge(fn.role, f"AwsSolutions-IAM5[Resource::<{bucket_id}.Arn>/shopify/*]",
                    "Receiver can PutObject only within the shopify/* prefix of its "
                    "payload bucket.")
        self.alarms = [*self.receiver.alarms, *self.api.alarms, *self.events.alarms]
        CfnOutput(self, "WebhookUrl", value=f"{self.api.url}webhooks/shopify",
                  description="Register this URL as the Shopify webhook endpoint")
        CfnOutput(self, "SigningSecretArn", value=signing_secret.secret_arn,
                  description="Store the Shopify app client secret in this secret")

    @staticmethod
    def pattern_for_topic(*topics: str) -> events.EventPattern:
        """EventBridge pattern matching the given Shopify topics, e.g. ``orders/create``."""
        return events.EventPattern(source=["toolkit.shopify"],
                                   detail_type=[f"shopify.{t}" for t in topics])
