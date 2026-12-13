"""Durable event records written in the same DynamoDB transaction as an order mutation.

No TTL: only the dispatcher deletes successfully published records. Delivery is at least once;
consumers must deduplicate on ``event_id`` and must not assume event ordering.
"""

from __future__ import annotations

import json
import os
import uuid


def event_item(detail_type: str, detail: dict) -> dict:
    event_id = uuid.uuid4().hex
    return {
        "pk": {"S": event_id},
        "detail_type": {"S": detail_type},
        "detail": {"S": json.dumps({**detail, "event_id": event_id}, separators=(",", ":"))},
    }


def put_action(item: dict) -> dict:
    return {"Put": {
        "TableName": os.environ["OUTBOX_TABLE"], "Item": item,
        "ConditionExpression": "attribute_not_exists(pk)",
    }}


def conditional_failure(exc: BaseException) -> bool:
    response = getattr(exc, "response", {})
    if not isinstance(response, dict):
        return False
    if response.get("Error", {}).get("Code") == "TransactionCanceledException":
        reasons = response.get("CancellationReasons", [])
        # Only the order operation may conflict; never hide capacity or permission errors.
        return bool(reasons) and reasons[0].get("Code") == "ConditionalCheckFailed" and all(
            r.get("Code") in (None, "None") for r in reasons[1:]
        )
    return False
