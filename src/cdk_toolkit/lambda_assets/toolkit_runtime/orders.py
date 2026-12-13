"""Generic restaurant order model: validation, totals and status transitions.

Callers should use an opaque ``customer_reference`` and avoid personal data in free text.
Money is always integer minor units (e.g. cents) to avoid floating-point rounding errors.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_SKU = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")

MAX_LINE_ITEMS = 100
MAX_QUANTITY = 99
MAX_MODIFIERS = 20
MAX_UNIT_PRICE = 1_000_000  # minor units
MAX_SERIALIZED_BYTES = 60 * 1024
MAX_TEXT = 500


class OrderStatus(StrEnum):
    RECEIVED = "RECEIVED"
    ACCEPTED = "ACCEPTED"
    PREPARING = "PREPARING"
    READY = "READY"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


class Channel(StrEnum):
    DINE_IN = "dine_in"
    TAKEAWAY = "takeaway"
    DELIVERY = "delivery"
    ONLINE = "online"


ALLOWED_TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    OrderStatus.RECEIVED: frozenset({OrderStatus.ACCEPTED, OrderStatus.REJECTED,
                                     OrderStatus.CANCELLED}),
    OrderStatus.ACCEPTED: frozenset({OrderStatus.PREPARING, OrderStatus.CANCELLED}),
    OrderStatus.PREPARING: frozenset({OrderStatus.READY, OrderStatus.CANCELLED}),
    OrderStatus.READY: frozenset({OrderStatus.COMPLETED}),
    OrderStatus.COMPLETED: frozenset(),
    OrderStatus.CANCELLED: frozenset(),
    OrderStatus.REJECTED: frozenset(),
}


class OrderValidationError(ValueError):
    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


class InvalidTransitionError(ValueError):
    pass


@dataclass(frozen=True)
class Modifier:
    name: str
    price: int = 0


@dataclass(frozen=True)
class LineItem:
    sku: str
    name: str
    quantity: int
    unit_price: int
    modifiers: tuple[Modifier, ...] = ()

    @property
    def total(self) -> int:
        return self.quantity * (self.unit_price + sum(m.price for m in self.modifiers))


@dataclass(frozen=True)
class Order:
    order_id: str
    location_id: str
    channel: Channel
    currency: str
    items: tuple[LineItem, ...]
    tip: int = 0
    notes: str = ""
    customer_reference: str | None = None
    metadata: dict[str, str] = field(default_factory=dict)

    @property
    def subtotal(self) -> int:
        return sum(item.total for item in self.items)

    @property
    def total(self) -> int:
        return self.subtotal + self.tip

    @property
    def key(self) -> str:
        return f"{self.location_id}#{self.order_id}"

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["channel"] = self.channel.value
        data["subtotal"] = self.subtotal
        data["total"] = self.total
        return data

    def fingerprint(self) -> str:
        """Stable hash of the order content, used to detect conflicting duplicates."""
        canonical = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _int(value: Any, name: str, low: int, high: int, errors: list[str]) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        errors.append(f"{name} must be an integer between {low} and {high}")
        return 0
    return value


def _text(value: Any, name: str, errors: list[str], *, required: bool = True,
          max_len: int = 100) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()) or len(value) > max_len:
        errors.append(f"{name} must be a {'non-empty ' if required else ''}string of at most "
                      f"{max_len} characters")
        return ""
    return value.strip()


def validate_order(payload: Any) -> Order:
    """Validate an untrusted payload and return an :class:`Order` or raise with all errors."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        raise OrderValidationError(["order must be a JSON object"])

    allowed_fields = {"order_id", "location_id", "channel", "currency", "items", "tip", "notes",
                      "customer_reference", "metadata"}
    unknown = sorted(set(payload) - allowed_fields)
    if unknown:
        errors.append(f"unknown fields: {', '.join(unknown)}")

    order_id = payload.get("order_id")
    if not isinstance(order_id, str) or not _ID.fullmatch(order_id):
        errors.append("order_id must match ^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    location_id = payload.get("location_id")
    if not isinstance(location_id, str) or not _ID.fullmatch(location_id):
        errors.append("location_id must match ^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
    try:
        channel = Channel(payload.get("channel"))
    except ValueError:
        errors.append(f"channel must be one of {', '.join(c.value for c in Channel)}")
        channel = Channel.ONLINE
    currency = payload.get("currency")
    if not isinstance(currency, str) or not _CURRENCY.fullmatch(currency):
        errors.append("currency must be an ISO 4217 code such as USD")

    raw_items = payload.get("items")
    items: list[LineItem] = []
    if not isinstance(raw_items, list) or not 1 <= len(raw_items) <= MAX_LINE_ITEMS:
        errors.append(f"items must be a list of 1 to {MAX_LINE_ITEMS} line items")
        raw_items = []
    for i, raw in enumerate(raw_items):
        prefix = f"items[{i}]"
        if not isinstance(raw, dict):
            errors.append(f"{prefix} must be an object")
            continue
        if set(raw) - {"sku", "name", "quantity", "unit_price", "modifiers"}:
            errors.append(f"{prefix} contains unknown fields")
        sku = raw.get("sku")
        if not isinstance(sku, str) or not _SKU.fullmatch(sku):
            errors.append(f"{prefix}.sku is invalid")
        name = _text(raw.get("name"), f"{prefix}.name", errors)
        quantity = _int(raw.get("quantity"), f"{prefix}.quantity", 1, MAX_QUANTITY, errors)
        unit_price = _int(raw.get("unit_price"), f"{prefix}.unit_price", 0, MAX_UNIT_PRICE,
                          errors)
        modifiers: list[Modifier] = []
        raw_mods = raw.get("modifiers", [])
        if not isinstance(raw_mods, list) or len(raw_mods) > MAX_MODIFIERS:
            errors.append(f"{prefix}.modifiers must be a list of at most {MAX_MODIFIERS}")
            raw_mods = []
        for j, mod in enumerate(raw_mods):
            if not isinstance(mod, dict):
                errors.append(f"{prefix}.modifiers[{j}] must be an object")
                continue
            if set(mod) - {"name", "price"}:
                errors.append(f"{prefix}.modifiers[{j}] contains unknown fields")
            modifiers.append(Modifier(
                name=_text(mod.get("name"), f"{prefix}.modifiers[{j}].name", errors),
                price=_int(mod.get("price", 0), f"{prefix}.modifiers[{j}].price", 0,
                           MAX_UNIT_PRICE, errors),
            ))
        items.append(LineItem(str(sku), name, quantity, unit_price, tuple(modifiers)))

    tip = _int(payload.get("tip", 0), "tip", 0, MAX_UNIT_PRICE, errors)
    notes = _text(payload.get("notes"), "notes", errors, required=False, max_len=MAX_TEXT)
    customer_reference = payload.get("customer_reference")
    if customer_reference is not None and (
        not isinstance(customer_reference, str) or not _ID.fullmatch(customer_reference)
    ):
        errors.append("customer_reference must be an opaque identifier, not personal data")
    metadata = payload.get("metadata", {})
    if not isinstance(metadata, dict) or len(metadata) > 20 or not all(
        isinstance(k, str) and isinstance(v, str) and len(k) <= 64 and len(v) <= 256
        for k, v in metadata.items()
    ):
        errors.append("metadata must be at most 20 string key/value pairs")
        metadata = {}

    if errors:
        raise OrderValidationError(errors)
    order = Order(
        order_id=str(order_id), location_id=str(location_id), channel=channel,
        currency=str(currency), items=tuple(items), tip=tip, notes=notes,
        customer_reference=customer_reference, metadata=dict(metadata),
    )
    if len(json.dumps(order.to_dict(), separators=(",", ":")).encode()) > MAX_SERIALIZED_BYTES:
        raise OrderValidationError(["serialized order must not exceed 60 KiB"])
    return order


def check_transition(current: OrderStatus | str, target: OrderStatus | str) -> OrderStatus:
    """Return the target status or raise :class:`InvalidTransitionError`."""
    try:
        current_status = OrderStatus(current)
        target_status = OrderStatus(target)
    except ValueError as exc:
        raise InvalidTransitionError(f"unknown status: {exc}") from exc
    if target_status not in ALLOWED_TRANSITIONS[current_status]:
        raise InvalidTransitionError(
            f"cannot move order from {current_status.value} to {target_status.value}"
        )
    return target_status
