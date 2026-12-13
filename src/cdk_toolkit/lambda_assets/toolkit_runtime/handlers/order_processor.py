"""SQS consumer that persists orders exactly once and publishes ``order.received``.

* Invalid orders are permanent failures: an ``order.rejected`` event is published and the
  message is acknowledged (it would never succeed on retry).
* Transient failures (throttling, timeouts) are reported as batch item failures, retried by
  SQS, and moved to the dead-letter queue after the queue's ``max_receive_count``.
* Duplicate deliveries are detected with a conditional write. A record whose event was not yet
  published (a crash between the write and the publish) is re-published on the retry, so no
  ``order.received`` event is lost (at-least-once delivery to EventBridge consumers).

Environment: ORDERS_TABLE, EVENT_BUS_NAME, ORDER_RETENTION_DAYS (optional TTL; 0 disables).
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

from .. import orders
from ..batch import PermanentError, process_sqs_batch, record_json
from ..events import EventPublisher
from ..retry import call_with_retry

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

EVENT_SOURCE = "toolkit.orders"
_clients: dict[str, Any] = {}


def _client(name: str) -> Any:
    if name not in _clients:
        import boto3

        _clients[name] = boto3.client(name)
    return _clients[name]


def _publisher() -> EventPublisher:
    return EventPublisher(os.environ["EVENT_BUS_NAME"], EVENT_SOURCE, client=_client("events"))


def _is_conditional_failure(exc: BaseException) -> bool:
    response = getattr(exc, "response", None)
    return isinstance(response, dict) and response.get("Error", {}).get(
        "Code") == "ConditionalCheckFailedException"


def _received_detail(order: orders.Order) -> dict:
    return {"order": order.to_dict(), "status": orders.OrderStatus.RECEIVED.value}


def handle_record(record: dict) -> None:
    message = record_json(record)
    if not isinstance(message, dict):
        raise PermanentError("message must be a JSON object")
    try:
        order = orders.validate_order(message.get("order"))
    except orders.OrderValidationError as exc:
        raise PermanentError(str(exc)) from exc

    table = os.environ["ORDERS_TABLE"]
    ddb = _client("dynamodb")
    key = {"pk": {"S": order.key}}
    now = int(time.time())
    item = {
        **key,
        "order": {"S": json.dumps(order.to_dict(), separators=(",", ":"))},
        "fingerprint": {"S": order.fingerprint()},
        "status": {"S": orders.OrderStatus.RECEIVED.value},
        "location_id": {"S": order.location_id},
        "created_at": {"N": str(now)},
        "updated_at": {"N": str(now)},
        "event_published": {"BOOL": False},
    }
    retention_days = int(os.environ.get("ORDER_RETENTION_DAYS", "0"))
    if retention_days > 0:
        item["expires_at"] = {"N": str(now + retention_days * 86400)}
    try:
        call_with_retry(lambda: ddb.put_item(
            TableName=table, Item=item, ConditionExpression="attribute_not_exists(pk)"))
    except Exception as exc:
        if not _is_conditional_failure(exc):
            raise
        existing = ddb.get_item(TableName=table, Key=key, ConsistentRead=True).get("Item", {})
        if existing.get("fingerprint", {}).get("S") != order.fingerprint():
            raise PermanentError(f"order {order.key} already exists with different content"
                                 ) from exc
        if existing.get("event_published", {}).get("BOOL", False):
            logger.info("Duplicate order ignored", extra={"order_key": order.key})
            return
    call_with_retry(lambda: _publisher().publish("order.received", _received_detail(order)))
    call_with_retry(lambda: ddb.update_item(
        TableName=table, Key=key, UpdateExpression="SET event_published = :true",
        ExpressionAttributeValues={":true": {"BOOL": True}}))
    logger.info("Order received", extra={"order_key": order.key, "total": order.total})


def on_permanent_failure(record: dict, exc: Exception) -> None:
    _publisher().publish("order.rejected", {
        "message_id": record.get("messageId"), "reason": str(exc)[:1000]})


def handler(event: dict, context: Any = None) -> dict:
    return process_sqs_batch(event, handle_record, on_permanent_failure=on_permanent_failure)
