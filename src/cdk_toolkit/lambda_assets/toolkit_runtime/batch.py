"""SQS partial batch failure handling for Lambda event source mappings.

Requires ``ReportBatchItemFailures`` on the event source (``ResilientQueue`` consumers set it).
Transient failures are reported so only those messages are retried (and eventually moved to the
dead-letter queue). Permanent failures, such as validation errors, are passed to
``on_permanent_failure`` and acknowledged, so poison messages do not cycle until they reach the DLQ.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)


class PermanentError(Exception):
    """Raise from a record handler when retrying cannot succeed."""


def process_sqs_batch(
    event: dict,
    handle_record: Callable[[dict], Any],
    *,
    on_permanent_failure: Callable[[dict, Exception], Any] | None = None,
    permanent_errors: tuple[type[Exception], ...] = (PermanentError,),
    fifo: bool = False,
) -> dict:
    failures: list[dict[str, str]] = []
    records = event.get("Records", [])
    fifo = fifo or any(r.get("eventSourceARN", "").endswith(".fifo") for r in records)
    for index, record in enumerate(records):
        message_id = record.get("messageId", "")
        try:
            handle_record(record)
        except permanent_errors as exc:
            logger.warning(
                "Permanent failure; message acknowledged",
                extra={"message_id": message_id, "error_type": type(exc).__name__},
            )
            if on_permanent_failure is not None:
                try:
                    on_permanent_failure(record, exc)
                except Exception:
                    logger.exception("on_permanent_failure failed; message will be retried")
                    failures.append({"itemIdentifier": message_id})
        except Exception:
            logger.exception("Transient failure; message will be retried",
                             extra={"message_id": message_id})
            failures.append({"itemIdentifier": message_id})
        if fifo and failures:
            # Preserve FIFO order: no later message can succeed before the failed message.
            failures.extend({"itemIdentifier": r.get("messageId", "")}
                            for r in records[index + 1:])
            break
    return {"batchItemFailures": failures}


def record_json(record: dict) -> Any:
    try:
        return json.loads(record.get("body") or "")
    except json.JSONDecodeError as exc:
        raise PermanentError("message body is not valid JSON") from exc
