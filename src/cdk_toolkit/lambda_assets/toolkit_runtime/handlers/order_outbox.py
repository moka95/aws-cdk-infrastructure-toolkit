"""Scheduled dispatcher for durable order events. Runs every minute; never expires pending data.

A crash after publish but before delete causes a duplicate with the same event_id. A bounded
Lambda invocation may leave work for the next scheduled run. Monitor errors and outbox growth.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from ..events import EventPublisher
from ..retry import call_with_retry

logger = logging.getLogger(__name__)
_clients: dict[str, Any] = {}


def _client(name: str) -> Any:
    if name not in _clients:
        import boto3

        _clients[name] = boto3.client(name)
    return _clients[name]


def handler(event: dict, context: Any = None) -> dict:
    ddb = _client("dynamodb")
    table = os.environ["OUTBOX_TABLE"]
    publisher = EventPublisher(os.environ["EVENT_BUS_NAME"], "toolkit.orders",
                               client=_client("events"))
    cursor: dict = {}
    published = 0
    failed = False
    while True:
        page = ddb.scan(TableName=table, ConsistentRead=True, Limit=25, **cursor)
        for item in page.get("Items", []):
            if context is not None and context.get_remaining_time_in_millis() < 5000:
                logger.warning("Outbox work remains for the next scheduled invocation")
                if failed:
                    raise RuntimeError("Outbox delivery failed before invocation deadline")
                return {"published": published, "pending": True}
            try:
                call_with_retry(lambda item=item: publisher.publish(
                    item["detail_type"]["S"], json.loads(item["detail"]["S"])))
                call_with_retry(lambda item=item: ddb.delete_item(
                    TableName=table, Key={"pk": item["pk"]}))
                published += 1
            except Exception:
                # Keep the durable record, continue past poison entries, and alarm on failure.
                logger.exception("Outbox delivery failed", extra={"event_id": item["pk"]["S"]})
                failed = True
        if not page.get("LastEvaluatedKey"):
            break
        cursor = {"ExclusiveStartKey": page["LastEvaluatedKey"]}
    if failed:
        raise RuntimeError("Outbox events remain pending; next scheduled run will retry")
    return {"published": published, "pending": False}
