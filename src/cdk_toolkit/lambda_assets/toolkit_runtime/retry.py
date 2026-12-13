"""Retries with capped exponential backoff and full jitter.

See https://aws.amazon.com/builders-library/timeouts-retries-and-backoff-with-jitter/
"""

from __future__ import annotations

import functools
import logging
import random
import time
from collections.abc import Callable, Iterator
from typing import Any, TypeVar

T = TypeVar("T")
logger = logging.getLogger(__name__)

TRANSIENT_AWS_ERROR_CODES = frozenset(
    {
        "InternalError",
        "InternalFailure",
        "InternalServerError",
        "LimitExceededException",
        "ProvisionedThroughputExceededException",
        "RequestLimitExceeded",
        "RequestThrottled",
        "RequestTimeout",
        "RequestTimeoutException",
        "ServiceUnavailable",
        "SlowDown",
        "Throttling",
        "ThrottlingException",
        "TooManyRequestsException",
        "TransactionInProgressException",
    }
)

_TRANSIENT_EXCEPTION_NAMES = frozenset(
    {
        "ConnectionClosedError",
        "ConnectTimeoutError",
        "EndpointConnectionError",
        "ReadTimeoutError",
    }
)


def is_transient_error(exc: BaseException) -> bool:
    """Return True for throttling, timeouts and server-side AWS errors.

    Works on botocore exceptions without importing botocore.
    """
    if type(exc).__name__ in _TRANSIENT_EXCEPTION_NAMES:
        return True
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        code = response.get("Error", {}).get("Code", "")
        status = response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0)
        return code in TRANSIENT_AWS_ERROR_CODES or (isinstance(status, int) and status >= 500)
    return False


def backoff_delays(
    attempts: int,
    *,
    base_delay: float = 0.1,
    max_delay: float = 2.0,
    rng: Callable[[], float] = random.random,
) -> Iterator[float]:
    """Yield ``attempts - 1`` sleep durations using capped exponential backoff and full jitter."""
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    if base_delay < 0 or max_delay < 0:
        raise ValueError("delays must not be negative")
    for retry_number in range(attempts - 1):
        cap = min(max_delay, base_delay * (2**retry_number))
        yield cap * rng()


def call_with_retry(
    fn: Callable[[], T],
    *,
    attempts: int = 3,
    base_delay: float = 0.1,
    max_delay: float = 2.0,
    should_retry: Callable[[BaseException], bool] = is_transient_error,
    sleep: Callable[[float], Any] = time.sleep,
    rng: Callable[[], float] = random.random,
) -> T:
    """Call ``fn`` and retry it while ``should_retry`` returns True for the raised error.

    The final error is re-raised unchanged. Non-retryable errors are raised immediately.
    """
    delays = backoff_delays(attempts, base_delay=base_delay, max_delay=max_delay, rng=rng)
    attempt = 1
    while True:
        try:
            return fn()
        except Exception as exc:
            if not should_retry(exc):
                raise
            delay = next(delays, None)
            if delay is None:
                raise
            logger.warning(
                "Retrying after transient error",
                extra={"attempt": attempt, "delay_seconds": round(delay, 3),
                       "error_type": type(exc).__name__},
            )
            sleep(delay)
            attempt += 1


def retrying(**options: Any) -> Callable[[Callable[..., T]], Callable[..., T]]:
    """Decorator form of :func:`call_with_retry`."""

    def decorator(fn: Callable[..., T]) -> Callable[..., T]:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> T:
            return call_with_retry(lambda: fn(*args, **kwargs), **options)

        return wrapper

    return decorator
