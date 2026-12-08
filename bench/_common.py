"""Shared helpers for benchmark scripts."""

import statistics

import asyncpg

from ledger.config import settings

DSN = settings.database_url.replace("postgresql+asyncpg://", "postgresql://")


def assert_local_db() -> None:
    if "localhost" not in DSN and "127.0.0.1" not in DSN:
        raise SystemExit(f"Refusing to wipe non-local database: {DSN}")


async def reset_database(conn: asyncpg.Connection) -> None:
    # Triggers are disabled only for the cleanup, never during measurement.
    await conn.execute("SET session_replication_role = replica")
    await conn.execute(
        "TRUNCATE entries, transfers, idempotency_keys, accounts, api_clients "
        "RESTART IDENTITY CASCADE"
    )
    await conn.execute("SET session_replication_role = DEFAULT")


def report(n: int, total: float, latencies: list[float]) -> None:
    q = statistics.quantiles(latencies, n=100)
    print(f"transactions: {n}")
    print(f"throughput:   {n / total:.0f} tx/s")
    print(f"p50: {q[49] * 1000:.2f} ms   p95: {q[94] * 1000:.2f} ms   p99: {q[98] * 1000:.2f} ms")
