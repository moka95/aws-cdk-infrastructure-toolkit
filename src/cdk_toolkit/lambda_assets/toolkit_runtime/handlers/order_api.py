"""Restaurant order API (HTTP API, IAM-authenticated by default).

Routes:
    POST /orders                                         validate and enqueue -> 202
    GET  /locations/{location_id}/orders/{order_id}      read an order
    POST /locations/{location_id}/orders/{order_id}/status   change status (state machine)

Environment: ORDERS_TABLE, ORDER_QUEUE_URL, EVENT_BUS_NAME.
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from typing import Any

from .. import http, orders, outbox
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


def _is_conditional_failure(exc: BaseException) -> bool:
    return outbox.conditional_failure(exc)


def create_order(event: dict) -> dict:
    payload = http.json_body(event)
    try:
        order = orders.validate_order(payload)
    except orders.OrderValidationError as exc:
        return http.json_response(400, {"message": "invalid order", "errors": exc.errors})
    message = {"order": payload, "accepted_at": int(time.time())}
    call_with_retry(lambda: _client("sqs").send_message(
        QueueUrl=os.environ["ORDER_QUEUE_URL"], MessageBody=json.dumps(message)))
    return http.json_response(202, {
        "order_id": order.order_id, "location_id": order.location_id,
        "status": orders.OrderStatus.RECEIVED.value, "total": order.total,
        "currency": order.currency,
    })


def _key(event: dict) -> dict | None:
    location_id = http.path_parameter(event, "location_id") or ""
    order_id = http.path_parameter(event, "order_id") or ""
    if not orders._ID.fullmatch(location_id) or not orders._ID.fullmatch(order_id):
        return None
    return {"pk": {"S": f"{location_id}#{order_id}"}}


def get_order(event: dict) -> dict:
    key = _key(event)
    if key is None:
        return http.json_response(400, {"message": "invalid identifiers"})
    item = _client("dynamodb").get_item(
        TableName=os.environ["ORDERS_TABLE"], Key=key, ConsistentRead=True).get("Item")
    if not item:
        return http.json_response(404, {"message": "order not found"})
    return http.json_response(200, {
        "order": json.loads(item["order"]["S"]),
        "status": item["status"]["S"],
        "updated_at": int(item["updated_at"]["N"]),
        "version": int(item.get("version", {"N": "0"})["N"]),
    })


def update_status(event: dict) -> dict:
    key = _key(event)
    if key is None:
        return http.json_response(400, {"message": "invalid identifiers"})
    body = http.json_body(event, max_bytes=4096)
    if not isinstance(body, dict) or not isinstance(body.get("status"), str):
        return http.json_response(400, {"message": "body must contain a status"})
    table = os.environ["ORDERS_TABLE"]
    item = _client("dynamodb").get_item(TableName=table, Key=key, ConsistentRead=True).get("Item")
    if not item:
        return http.json_response(404, {"message": "order not found"})
    current = item["status"]["S"]
    expected = body.get("expected_status")
    if expected is not None and expected != current:
        return http.json_response(409, {"message": "status changed", "status": current})
    try:
        target = orders.check_transition(current, body["status"])
    except orders.InvalidTransitionError as exc:
        return http.json_response(409, {"message": str(exc), "status": current})
    now = int(time.time())
    location_id, order_id = key["pk"]["S"].split("#", 1)
    version = int(item.get("version", {"N": "0"})["N"]) + 1
    pending = outbox.event_item("order.status_changed", {
        "order_id": order_id, "location_id": location_id,
        "previous_status": current, "status": target.value, "changed_at": now,
        "version": version})
    token = uuid.uuid4().hex
    try:
        call_with_retry(lambda: _client("dynamodb").transact_write_items(
            ClientRequestToken=token,
            TransactItems=[{"Update": {
                "TableName": table, "Key": key,
                "UpdateExpression": "SET #status = :target, updated_at = :now, version = :version",
                "ConditionExpression": "#status = :current",
                "ExpressionAttributeNames": {"#status": "status"},
                "ExpressionAttributeValues": {":target": {"S": target.value},
                    ":current": {"S": current}, ":now": {"N": str(now)},
                    ":version": {"N": str(version)}},
            }}, outbox.put_action(pending)]))
    except Exception as exc:
        if _is_conditional_failure(exc):
            return http.json_response(409, {"message": "status changed concurrently"})
        raise
    return http.json_response(200, {"order_id": order_id, "status": target.value})


ROUTES = {
    "POST /orders": create_order,
    "GET /locations/{location_id}/orders/{order_id}": get_order,
    "POST /locations/{location_id}/orders/{order_id}/status": update_status,
}


def handler(event: dict, context: Any = None) -> dict:
    route = ROUTES.get(http.route_key(event))
    if route is None:
        return http.json_response(404, {"message": "not found"})
    try:
        return route(event)
    except http.BadRequestError as exc:
        return http.json_response(400, {"message": str(exc)})
    except Exception:
        logger.exception("Unhandled error")
        return http.json_response(500, {"message": "internal error"})
