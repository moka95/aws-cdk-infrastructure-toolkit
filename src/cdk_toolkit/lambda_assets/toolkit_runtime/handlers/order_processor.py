"""SQS consumer: atomically persist each new order and its durable outbox event.

Invalid/conflicting orders publish order.rejected before acknowledgement; publication failures
retry through SQS. Duplicate inserts never replace order state or create another outbox event.
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from typing import Any

from .. import orders, outbox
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
    return outbox.conditional_failure(exc)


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
        "version": {"N": "0"},
    }
    retention_days = int(os.environ.get("ORDER_RETENTION_DAYS", "0"))
    if retention_days > 0:
        item["expires_at"] = {"N": str(now + retention_days * 86400)}
    pending = outbox.event_item("order.received", {**_received_detail(order), "version": 0})
    token = uuid.uuid4().hex
    try:
        call_with_retry(lambda: ddb.transact_write_items(
            ClientRequestToken=token,
            TransactItems=[{"Put": {"TableName": table, "Item": item,
                "ConditionExpression": "attribute_not_exists(pk)"}}, outbox.put_action(pending)]))
    except Exception as exc:
        if not _is_conditional_failure(exc):
            raise
        existing = ddb.get_item(TableName=table, Key=key, ConsistentRead=True).get("Item", {})
        if not existing:
            # TTL/operator deletion can occur between the failed condition and the read.
            # Retry intake instead of rejecting a new order as conflicting with nothing.
            raise RuntimeError("order disappeared during duplicate check; retry intake") from exc
        if existing.get("fingerprint", {}).get("S") != order.fingerprint():
            raise PermanentError(f"order {order.key} already exists with different content"
                                 ) from exc
        if existing.get("event_published") == {"BOOL": False}:
            # Upgrade recovery: v0.2.0 persisted the order before publishing its initial event.
            # Move that pending event into the outbox atomically; only one retry can do so.
            try:
                call_with_retry(lambda: ddb.transact_write_items(
                    ClientRequestToken=token,
                    TransactItems=[{"Update": {
                        "TableName": table, "Key": key,
                        "UpdateExpression": "SET event_published = :true",
                        "ConditionExpression": "event_published = :false",
                        "ExpressionAttributeValues": {":true": {"BOOL": True},
                                                      ":false": {"BOOL": False}},
                    }}, outbox.put_action(pending)]))
            except Exception as legacy_exc:
                if not _is_conditional_failure(legacy_exc):
                    raise
        logger.info("Duplicate order ignored", extra={"order_key": order.key})
        return
    logger.info("Order received", extra={"order_key": order.key, "total": order.total})


def on_permanent_failure(record: dict, exc: Exception) -> None:
    _publisher().publish("order.rejected", {
        "message_id": record.get("messageId"), "reason": str(exc)[:1000]})


def handler(event: dict, context: Any = None) -> dict:
    return process_sqs_batch(event, handle_record, on_permanent_failure=on_permanent_failure)
