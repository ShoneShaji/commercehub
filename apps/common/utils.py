"""
Idiomatic Python utilities: context managers, decorators, generators, and money helpers.
"""

from __future__ import annotations

import csv
import functools
import hashlib
import json
import logging
import time
from contextlib import contextmanager
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Callable, Iterable, Iterator, ParamSpec, TypeVar

from django.db import connection

logger = logging.getLogger(__name__)

P = ParamSpec("P")
T = TypeVar("T")

TWO_PLACES = Decimal("0.01")


def quantize_money(amount: Decimal | int | float | str) -> Decimal:
    """Round monetary values deterministically using banker-safe HALF_UP to 2 decimal places."""
    return Decimal(str(amount)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def canonical_payload_hash(payload: dict[str, Any]) -> str:
    """Produce a deterministic SHA-256 hash of a JSON-serializable payload for idempotency checks."""
    serialized = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def log_execution(operation_name: str) -> Callable[[Callable[P, T]], Callable[P, T]]:
    """Decorator that logs execution latency and outcome for critical domain service calls."""

    def decorator(func: Callable[P, T]) -> Callable[P, T]:
        @functools.wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> T:
            start = time.perf_counter()
            try:
                result = func(*args, **kwargs)
                elapsed_ms = (time.perf_counter() - start) * 1000
                logger.info("operation=%s status=ok duration_ms=%.2f", operation_name, elapsed_ms)
                return result
            except Exception as exc:
                elapsed_ms = (time.perf_counter() - start) * 1000
                logger.warning(
                    "operation=%s status=error error=%s duration_ms=%.2f",
                    operation_name,
                    exc.__class__.__name__,
                    elapsed_ms,
                )
                raise

        return wrapper

    return decorator


@contextmanager
def query_budget(label: str, *, max_queries: int | None = None) -> Iterator[dict[str, Any]]:
    """
    Context manager that tracks wall time and SQL query count for profiling / regression checks.
    """
    start_time = time.perf_counter()
    start_queries = len(connection.queries)
    stats: dict[str, Any] = {"label": label, "queries": 0, "duration_ms": 0.0}
    try:
        yield stats
    finally:
        stats["duration_ms"] = round((time.perf_counter() - start_time) * 1000, 2)
        stats["queries"] = len(connection.queries) - start_queries
        if max_queries is not None and stats["queries"] > max_queries:
            logger.warning(
                "Query budget exceeded for %s: %d > %d (%.2fms)",
                label,
                stats["queries"],
                max_queries,
                stats["duration_ms"],
            )


class _EchoBuffer:
    """Write-only pseudo-buffer used with csv.writer for zero-copy streaming responses."""

    def write(self, value: str) -> str:
        return value


def stream_csv_rows(headers: list[str], rows: Iterable[list[Any]]) -> Iterator[str]:
    """
    Generator yielding CSV lines lazily so large order exports stay O(1) in memory.
    """
    writer = csv.writer(_EchoBuffer())
    yield writer.writerow(headers)
    for row in rows:
        yield writer.writerow(row)
