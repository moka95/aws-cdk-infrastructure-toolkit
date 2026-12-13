"""Cached Secrets Manager reads for Lambda (avoids a network call on every invocation)."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any


class SecretCache:
    def __init__(
        self,
        *,
        client: Any = None,
        ttl_seconds: int = 300,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._client = client
        self.ttl_seconds = ttl_seconds
        self._clock = clock
        self._values: dict[str, tuple[float, str]] = {}

    @property
    def client(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client("secretsmanager")
        return self._client

    def get(self, secret_id: str) -> str:
        now = self._clock()
        cached = self._values.get(secret_id)
        if cached and now - cached[0] < self.ttl_seconds:
            return cached[1]
        value = self.client.get_secret_value(SecretId=secret_id)["SecretString"]
        self._values[secret_id] = (now, value)
        return value

    def invalidate(self, secret_id: str | None = None) -> None:
        if secret_id is None:
            self._values.clear()
        else:
            self._values.pop(secret_id, None)
