"""EventBridge publishing that treats partial failures as errors.

``PutEvents`` returns HTTP 200 even when entries fail; callers must inspect
``FailedEntryCount``. Forgetting this silently drops events.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

MAX_ENTRY_BYTES = 256 * 1024


class EventPublishError(RuntimeError):
    def __init__(self, failures: list[dict]) -> None:
        codes = sorted({str(f.get("ErrorCode")) for f in failures})
        super().__init__(f"{len(failures)} event(s) failed: {', '.join(codes)}")
        self.failures = failures
        # Mark throttling/internal failures as transient for retry helpers.
        transient = {"ThrottlingException", "InternalFailure", "InternalException"}
        if any(f.get("ErrorCode") in transient for f in failures):
            self.response = {"Error": {"Code": "ThrottlingException"}}


class EventPublisher:
    def __init__(self, event_bus_name: str, source: str, *, client: Any = None) -> None:
        if not event_bus_name or not source:
            raise ValueError("event_bus_name and source are required")
        self.event_bus_name = event_bus_name
        self.source = source
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            import boto3

            self._client = boto3.client("events")
        return self._client

    def build_entry(self, detail_type: str, detail: Mapping[str, Any]) -> dict:
        entry = {
            "EventBusName": self.event_bus_name,
            "Source": self.source,
            "DetailType": detail_type,
            "Detail": json.dumps(detail, separators=(",", ":"), default=str),
        }
        size = sum(len(str(v).encode("utf-8")) for v in entry.values())
        if size > MAX_ENTRY_BYTES:
            raise ValueError(f"event entry is {size} bytes; the toolkit entry limit is 256 KiB")
        return entry

    def publish(self, detail_type: str, detail: Mapping[str, Any]) -> str:
        response = self.client.put_events(Entries=[self.build_entry(detail_type, detail)])
        if response.get("FailedEntryCount", 0):
            raise EventPublishError([e for e in response["Entries"] if e.get("ErrorCode")])
        return response["Entries"][0]["EventId"]
