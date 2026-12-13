"""Shopify webhook authentication.

Shopify signs each webhook with HMAC-SHA256 over the *raw* request body using the app's
client secret, and sends the base64 digest in ``X-Shopify-Hmac-Sha256``.
See https://shopify.dev/docs/apps/build/webhooks/subscribe/https#step-2-validate-the-origin-of-your-webhook-to-ensure-its-coming-from-shopify
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

HMAC_HEADER = "x-shopify-hmac-sha256"
TOPIC_HEADER = "x-shopify-topic"
SHOP_DOMAIN_HEADER = "x-shopify-shop-domain"
WEBHOOK_ID_HEADER = "x-shopify-webhook-id"
EVENT_ID_HEADER = "x-shopify-event-id"
API_VERSION_HEADER = "x-shopify-api-version"
TRIGGERED_AT_HEADER = "x-shopify-triggered-at"

_SHOP_DOMAIN = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}\.myshopify\.com$")
_TOPIC = re.compile(r"^[a-z0-9_]+(/[a-z0-9_]+)+$")
_WEBHOOK_ID = re.compile(r"^[A-Za-z0-9-]{1,128}$")


class WebhookHeaderError(ValueError):
    """Raised when required Shopify headers are missing or malformed."""


@dataclass(frozen=True)
class WebhookMetadata:
    topic: str
    shop_domain: str
    webhook_id: str
    event_id: str | None = None
    api_version: str | None = None
    triggered_at: str | None = None

    @property
    def idempotency_key(self) -> str:
        # Shopify keeps X-Shopify-Webhook-Id unchanged when it retries a delivery.
        return f"shopify#{self.shop_domain}#{self.topic}#{self.webhook_id}"


def compute_hmac(secret: str | bytes, body: bytes) -> str:
    """Return the base64-encoded HMAC-SHA256 digest Shopify would send for ``body``."""
    key = secret.encode("utf-8") if isinstance(secret, str) else secret
    digest = hmac.new(key, body, hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def verify_hmac(body: bytes, received: str | None, secrets: str | Iterable[str]) -> bool:
    """Constant-time check of ``received`` against every configured secret.

    Multiple secrets allow zero-downtime rotation (current and previous).
    """
    if not received or not isinstance(body, bytes | bytearray):
        return False
    candidates = [secrets] if isinstance(secrets, str) else list(secrets)
    candidates = [s for s in candidates if s]
    if not candidates:
        return False
    try:
        received_bytes = received.strip().encode("ascii")
    except UnicodeEncodeError:
        return False
    matched = False
    for secret in candidates:
        expected = compute_hmac(secret, bytes(body)).encode("ascii")
        # Evaluate every candidate so timing does not reveal which secret matched.
        matched |= hmac.compare_digest(expected, received_bytes)
    return matched


def parse_signing_secrets(secret_string: str) -> list[str]:
    """Parse a Secrets Manager value into a list of signing secrets.

    Accepts a plain string, or JSON ``{"current": "...", "previous": "..."}``.
    """
    value = secret_string.strip()
    if value.startswith("{"):
        data = json.loads(value)
        secrets = [data.get("current"), data.get("previous")]
        return [s for s in secrets if isinstance(s, str) and s]
    return [value] if value else []


def parse_metadata(headers: Mapping[str, str]) -> WebhookMetadata:
    """Validate and extract Shopify webhook headers (header names are case-insensitive)."""
    lower = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    topic = lower.get(TOPIC_HEADER, "").strip()
    shop = lower.get(SHOP_DOMAIN_HEADER, "").strip().lower()
    webhook_id = lower.get(WEBHOOK_ID_HEADER, "").strip()
    event_id = lower.get(EVENT_ID_HEADER, "").strip() or None
    if len(topic) > 128 or not _TOPIC.fullmatch(topic):
        raise WebhookHeaderError("missing or invalid X-Shopify-Topic")
    if not _SHOP_DOMAIN.fullmatch(shop):
        raise WebhookHeaderError("missing or invalid X-Shopify-Shop-Domain")
    if not _WEBHOOK_ID.fullmatch(webhook_id):
        raise WebhookHeaderError("missing or invalid X-Shopify-Webhook-Id")
    if event_id is not None and not _WEBHOOK_ID.fullmatch(event_id):
        raise WebhookHeaderError("invalid X-Shopify-Event-Id")
    return WebhookMetadata(
        topic=topic,
        shop_domain=shop,
        webhook_id=webhook_id,
        event_id=event_id,
        api_version=lower.get(API_VERSION_HEADER) or None,
        triggered_at=lower.get(TRIGGERED_AT_HEADER) or None,
    )


def topic_allowed(topic: str, allowed: Iterable[str]) -> bool:
    """Return True when ``allowed`` is empty or contains ``topic``."""
    allowed_set = {t.strip() for t in allowed if t.strip()}
    return not allowed_set or topic in allowed_set
