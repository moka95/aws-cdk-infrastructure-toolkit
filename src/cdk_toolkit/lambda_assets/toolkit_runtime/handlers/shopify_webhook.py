"""Shopify webhook receiver: authenticate, de-duplicate, publish to EventBridge, respond fast.

Environment:
    SIGNING_SECRET_ARN    Secrets Manager secret holding the Shopify app client secret.
    IDEMPOTENCY_TABLE     DynamoDB table created by ``IdempotencyTable``.
    EVENT_BUS_NAME        EventBridge bus receiving ``shopify.<topic>`` events.
    PAYLOAD_BUCKET        S3 bucket for payloads too large for EventBridge (claim check).
    ALLOWED_TOPICS        Optional comma-separated topic allowlist, e.g. ``orders/create``.
    ALLOWED_SHOP_DOMAINS  Optional comma-separated ``*.myshopify.com`` allowlist.
    MAX_BODY_BYTES        Request size limit (default 1 MiB).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from typing import Any

from .. import http, shopify
from ..events import EventPublisher
from ..idempotency import ClaimStatus, IdempotencyLeaseLostError, IdempotencyStore
from ..retry import call_with_retry
from ..secrets import SecretCache

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

EVENT_SOURCE = "toolkit.shopify"
INLINE_PAYLOAD_LIMIT = 200 * 1024

_secrets = SecretCache()
_clients: dict[str, Any] = {}


def _client(name: str) -> Any:
    if name not in _clients:
        import boto3

        _clients[name] = boto3.client(name)
    return _clients[name]


def _csv_env(name: str) -> list[str]:
    return [v.strip() for v in os.environ.get(name, "").split(",") if v.strip()]


def _signing_secrets() -> list[str]:
    return shopify.parse_signing_secrets(_secrets.get(os.environ["SIGNING_SECRET_ARN"]))


def _publish(meta: shopify.WebhookMetadata, body: bytes) -> dict[str, Any]:
    detail: dict[str, Any] = {
        "shop_domain": meta.shop_domain,
        "topic": meta.topic,
        "webhook_id": meta.webhook_id,
        "event_id": meta.event_id,
        "api_version": meta.api_version,
        "triggered_at": meta.triggered_at,
        "payload_sha256": hashlib.sha256(body).hexdigest(),
    }
    publisher = EventPublisher(os.environ["EVENT_BUS_NAME"], EVENT_SOURCE,
                               client=_client("events"))
    inline = len(body) <= INLINE_PAYLOAD_LIMIT
    if inline:
        detail["payload"] = json.loads(body)
        try:
            publisher.build_entry(f"shopify.{meta.topic}", detail)
        except ValueError:
            # JSON escaping can expand a small UTF-8 body beyond the event entry limit.
            del detail["payload"]
            inline = False
    if not inline:
        digest = detail["payload_sha256"]
        key = f"shopify/{digest}.json"
        call_with_retry(lambda: _client("s3").put_object(
            Bucket=os.environ["PAYLOAD_BUCKET"], Key=key, Body=body,
            ContentType="application/json"))
        detail["payload_s3"] = {"bucket": os.environ["PAYLOAD_BUCKET"], "key": key}
    event_id = call_with_retry(lambda: publisher.publish(f"shopify.{meta.topic}", detail))
    return {"event_id": event_id}


def handler(event: dict, context: Any = None) -> dict:
    if http.method(event) != "POST":
        return http.json_response(405, {"message": "method not allowed"})
    try:
        body = http.raw_body(event)
    except http.BadRequestError:
        return http.json_response(400, {"message": "bad request"})
    if len(body) > int(os.environ.get("MAX_BODY_BYTES", str(1024 * 1024))):
        return http.json_response(413, {"message": "payload too large"})

    headers = http.headers(event)
    # Authenticate before parsing anything else from the request.
    if not shopify.verify_hmac(body, headers.get(shopify.HMAC_HEADER), _signing_secrets()):
        logger.warning("Rejected webhook with invalid signature")
        return http.json_response(401, {"message": "unauthorized"})

    try:
        meta = shopify.parse_metadata(headers)
        json.loads(body)
    except (shopify.WebhookHeaderError, ValueError) as exc:
        logger.warning("Rejected malformed webhook: %s", exc)
        return http.json_response(400, {"message": "bad request"})

    allowed_shops = _csv_env("ALLOWED_SHOP_DOMAINS")
    if allowed_shops and meta.shop_domain not in allowed_shops:
        logger.warning("Rejected webhook from unexpected shop", extra={"shop": meta.shop_domain})
        return http.json_response(403, {"message": "forbidden"})
    if not shopify.topic_allowed(meta.topic, _csv_env("ALLOWED_TOPICS")):
        # Acknowledge so Shopify does not retry a subscription we intentionally ignore.
        logger.info("Ignored webhook topic", extra={"topic": meta.topic})
        return http.json_response(200, {"status": "ignored"})

    store = IdempotencyStore(os.environ["IDEMPOTENCY_TABLE"], client=_client("dynamodb"))
    # Shopify authenticates only the body; delivery IDs, shop and topic are unsigned.
    # Bind replay deduplication to authenticated bytes, independent of mutable headers.
    key = (f"shopify-body#{hashlib.sha256(body).hexdigest()}"
           if os.environ.get("DEDUPLICATE_PAYLOADS", "false") == "true" else meta.idempotency_key)
    claim = store.claim(key)
    if claim.status is ClaimStatus.COMPLETED:
        return http.json_response(200, {"status": "duplicate"})
    if claim.status is ClaimStatus.IN_PROGRESS:
        # Non-2xx makes Shopify retry later, after the in-flight attempt has finished.
        return http.json_response(409, {"status": "in_progress"})
    try:
        result = _publish(meta, body)
    except Exception:
        logger.exception("Failed to publish webhook; Shopify will retry")
        store.release(claim)
        return http.json_response(500, {"message": "temporarily unavailable"})
    try:
        store.complete(claim, result)
    except IdempotencyLeaseLostError:
        # The event was published; a concurrent retry may publish it again (at-least-once).
        logger.warning("Idempotency lease expired before completion")
    logger.info("Accepted webhook", extra={"topic": meta.topic, "shop": meta.shop_domain})
    return http.json_response(200, {"status": "accepted"})
