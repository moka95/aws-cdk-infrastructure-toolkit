"""DynamoDB-backed idempotency with leases.

A caller claims a key before doing work. Exactly one concurrent caller wins the claim; others
see ``IN_PROGRESS`` (retry later) or ``COMPLETED`` (return the stored result). A claim that is
never completed (for example, the Lambda timed out) expires after ``lease_seconds`` so a retry
can take over. Records are removed by DynamoDB TTL after ``ttl_seconds``.

Table schema: partition key ``pk`` (string); TTL attribute ``expires_at``. The
``IdempotencyTable`` construct creates a matching table.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

IN_PROGRESS = "IN_PROGRESS"
COMPLETED = "COMPLETED"


class ClaimStatus(StrEnum):
    NEW = "NEW"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"


@dataclass(frozen=True)
class Claim:
    status: ClaimStatus
    key: str
    token: str | None = None
    result: Any = None


class IdempotencyInProgressError(RuntimeError):
    """Another invocation currently holds the lease for this key."""


class IdempotencyLeaseLostError(RuntimeError):
    """The lease expired and another invocation took over before completion."""


def _is_conditional_failure(exc: BaseException) -> bool:
    response = getattr(exc, "response", None)
    return (
        isinstance(response, dict)
        and response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"
    )


class IdempotencyStore:
    def __init__(
        self,
        table_name: str,
        *,
        client: Any = None,
        ttl_seconds: int = 7 * 24 * 3600,
        lease_seconds: int = 120,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not table_name:
            raise ValueError("table_name is required")
        if lease_seconds < 1 or ttl_seconds <= lease_seconds:
            raise ValueError("require 1 <= lease_seconds < ttl_seconds")
        self.table_name = table_name
        self._client = client
        self.ttl_seconds = ttl_seconds
        self.lease_seconds = lease_seconds
        self._clock = clock

    @property
    def client(self) -> Any:
        if self._client is None:
            import boto3  # provided by the Lambda runtime

            self._client = boto3.client("dynamodb")
        return self._client

    def claim(self, key: str) -> Claim:
        """Atomically claim ``key``. Never raises for duplicates; inspect ``Claim.status``."""
        if not key or len(key) > 1024:
            raise ValueError("idempotency key must be 1-1024 characters")
        now = int(self._clock())
        token = uuid.uuid4().hex
        try:
            self.client.put_item(
                TableName=self.table_name,
                Item={
                    "pk": {"S": key},
                    "status": {"S": IN_PROGRESS},
                    "token": {"S": token},
                    "lease_expires_at": {"N": str(now + self.lease_seconds)},
                    "expires_at": {"N": str(now + self.ttl_seconds)},
                },
                ConditionExpression=(
                    "attribute_not_exists(pk) OR expires_at < :now OR "
                    "(#status = :in_progress AND lease_expires_at < :now)"
                ),
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={
                    ":now": {"N": str(now)},
                    ":in_progress": {"S": IN_PROGRESS},
                },
            )
            return Claim(ClaimStatus.NEW, key, token)
        except Exception as exc:
            if not _is_conditional_failure(exc):
                raise
        existing = self.client.get_item(
            TableName=self.table_name, Key={"pk": {"S": key}}, ConsistentRead=True
        ).get("Item")
        if existing and existing.get("status", {}).get("S") == COMPLETED:
            raw = existing.get("result", {}).get("S")
            return Claim(ClaimStatus.COMPLETED, key, result=json.loads(raw) if raw else None)
        # Either in progress, or deleted between the two calls; both mean "try again later".
        return Claim(ClaimStatus.IN_PROGRESS, key)

    def complete(self, claim: Claim, result: Any = None) -> None:
        """Mark a claim completed and store a JSON-serializable result."""
        if claim.status is not ClaimStatus.NEW or not claim.token:
            raise ValueError("only a NEW claim can be completed")
        try:
            self.client.update_item(
                TableName=self.table_name,
                Key={"pk": {"S": claim.key}},
                UpdateExpression=(
                    "SET #status = :completed, #result = :result REMOVE lease_expires_at"
                ),
                ConditionExpression="#token = :token",
                ExpressionAttributeNames={
                    "#status": "status", "#result": "result", "#token": "token",
                },
                ExpressionAttributeValues={
                    ":completed": {"S": COMPLETED},
                    ":result": {"S": json.dumps(result, separators=(",", ":"), default=str)},
                    ":token": {"S": claim.token},
                },
            )
        except Exception as exc:
            if _is_conditional_failure(exc):
                raise IdempotencyLeaseLostError(claim.key) from exc
            raise

    def release(self, claim: Claim) -> None:
        """Delete our in-progress claim so the operation can be retried immediately."""
        if claim.status is not ClaimStatus.NEW or not claim.token:
            return
        try:
            self.client.delete_item(
                TableName=self.table_name,
                Key={"pk": {"S": claim.key}},
                ConditionExpression="#token = :token AND #status = :in_progress",
                ExpressionAttributeNames={"#token": "token", "#status": "status"},
                ExpressionAttributeValues={
                    ":token": {"S": claim.token},
                    ":in_progress": {"S": IN_PROGRESS},
                },
            )
        except Exception as exc:
            if not _is_conditional_failure(exc):
                raise

    def run_once(self, key: str, fn: Callable[[], Any]) -> tuple[Any, bool]:
        """Suppress completed duplicates. Returns ``(result, was_duplicate)``.

        This cannot guarantee at-most-once side effects: a crash after fn succeeds but before
        complete, or work outliving its lease, can execute fn again. Use transactional writes
        or the downstream service's idempotency key for payments and other external effects.

        Raises :class:`IdempotencyInProgressError` when another caller holds the lease.
        If ``fn`` raises, the claim is released and the error propagates.
        """
        claim = self.claim(key)
        if claim.status is ClaimStatus.COMPLETED:
            return claim.result, True
        if claim.status is ClaimStatus.IN_PROGRESS:
            raise IdempotencyInProgressError(key)
        try:
            result = fn()
        except BaseException:
            self.release(claim)
            raise
        self.complete(claim, result)
        return result, False
