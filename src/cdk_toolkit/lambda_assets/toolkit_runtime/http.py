"""Helpers for API Gateway (REST v1 and HTTP API v2) Lambda proxy events."""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping
from typing import Any


class BadRequestError(ValueError):
    """The request body could not be decoded."""


def headers(event: Mapping[str, Any]) -> dict[str, str]:
    """Return request headers with lower-case names."""
    raw = event.get("headers") or {}
    return {str(k).lower(): str(v) for k, v in raw.items() if v is not None}


def header(event: Mapping[str, Any], name: str) -> str | None:
    return headers(event).get(name.lower())


def raw_body(event: Mapping[str, Any]) -> bytes:
    """Return the exact request body bytes, decoding base64 when API Gateway encoded it."""
    body = event.get("body")
    if body is None:
        return b""
    if event.get("isBase64Encoded"):
        try:
            return base64.b64decode(body, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise BadRequestError("body is not valid base64") from exc
    return body.encode("utf-8") if isinstance(body, str) else bytes(body)


def json_body(event: Mapping[str, Any], *, max_bytes: int = 64 * 1024) -> Any:
    data = raw_body(event)
    if len(data) > max_bytes:
        raise BadRequestError("body too large")
    try:
        return json.loads(data or b"null")
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BadRequestError("body is not valid JSON") from exc


def method(event: Mapping[str, Any]) -> str:
    ctx = event.get("requestContext") or {}
    return str(ctx.get("http", {}).get("method") or event.get("httpMethod") or "").upper()


def route_key(event: Mapping[str, Any]) -> str:
    """Return e.g. ``"POST /orders"`` for both payload formats."""
    if event.get("routeKey"):
        return str(event["routeKey"])
    return f"{method(event)} {event.get('resource', '')}"


def path_parameter(event: Mapping[str, Any], name: str) -> str | None:
    return (event.get("pathParameters") or {}).get(name)


def json_response(status: int, body: Any, extra_headers: Mapping[str, str] | None = None) -> dict:
    response_headers = {
        "content-type": "application/json",
        "cache-control": "no-store",
        "x-content-type-options": "nosniff",
    }
    response_headers.update(extra_headers or {})
    return {"statusCode": status, "headers": response_headers, "body": json.dumps(body)}
