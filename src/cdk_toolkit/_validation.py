"""Synth-time validation helpers. Errors are raised early, before CloudFormation sees them."""

from __future__ import annotations

import re

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def require_range(name: str, value: int | float, low: int | float, high: int | float) -> None:
    if isinstance(value, bool) or not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}, got {value!r}")


def require_non_empty(name: str, value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must not be empty")


def require_emails(name: str, values: list[str] | tuple[str, ...]) -> None:
    for value in values:
        if not _EMAIL.match(value):
            raise ValueError(f"{name} contains an invalid email address: {value!r}")
