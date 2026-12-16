"""Prometheus metrics of the service.

Everything lives in the default registry of prometheus_client, so run uvicorn with one
worker: with several workers every process would count on its own.
Label values are bounded on purpose (route templates, operation names, error codes):
never label with an account id, a client id or a raw path.
"""

from __future__ import annotations

import time
from collections.abc import Generator
from contextlib import contextmanager

from prometheus_client import Counter, Gauge, Histogram
from sqlalchemy.pool import Pool, QueuePool

HTTP_REQUESTS = Counter(
    "ledger_http_requests_total",
    "HTTP requests handled, by method, route template and status code",
    ["method", "route", "status"],
)
HTTP_DURATION = Histogram(
    "ledger_http_request_duration_seconds",
    "Time to handle an HTTP request, by method and route template",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
HTTP_IN_PROGRESS = Gauge(
    "ledger_http_requests_in_progress", "HTTP requests being handled right now"
)
OPERATIONS = Counter(
    "ledger_operations_total",
    "Money operations that were committed, by operation and whether the result was a replay",
    ["operation", "replayed"],
)
REJECTIONS = Counter(
    "ledger_rejected_requests_total",
    "Requests answered with a handled error, by error code",
    ["code"],
)
LOCK_WAIT = Histogram(
    "ledger_lock_wait_seconds",
    "Time of the statement that locks account rows (includes the round trip to the database)",
    ["operation"],
    buckets=(0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)
POOL_CHECKED_OUT = Gauge("ledger_db_pool_checked_out", "Database connections in use")
POOL_IDLE = Gauge("ledger_db_pool_idle", "Database connections idle in the pool")
POOL_CAPACITY = Gauge(
    "ledger_db_pool_capacity", "Maximum number of connections (pool size plus overflow)"
)


def count_operation(operation: str, *, replayed: bool) -> None:
    OPERATIONS.labels(operation, "true" if replayed else "false").inc()


@contextmanager
def lock_timer(operation: str) -> Generator[None, None, None]:
    """Measure the statement that locks account rows (`with lock_timer("transfer"): ...`)."""
    started = time.perf_counter()
    try:
        yield
    finally:
        LOCK_WAIT.labels(operation).observe(time.perf_counter() - started)


def register_pool_metrics(pool: Pool, *, capacity: int) -> None:
    """Expose the pool state; the values are read at scrape time. Safe to call again."""
    if not isinstance(pool, QueuePool):
        return
    POOL_CHECKED_OUT.set_function(pool.checkedout)
    POOL_IDLE.set_function(pool.checkedin)
    POOL_CAPACITY.set(capacity)
