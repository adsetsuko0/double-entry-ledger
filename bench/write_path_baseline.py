"""Baseline write-path benchmark.

Simulates one deposit per transaction with raw SQL only (no application
logic): insert a transfer, update two balances, insert two entries.
Run it before and after schema changes to measure their cost.

WARNING: truncates all tables of the database from DATABASE_URL.
"""

import asyncio
import statistics
import sys
import time

import asyncpg

from ledger.config import settings

DSN = settings.database_url.replace("postgresql+asyncpg://", "postgresql://")
WARMUP = 100
AMOUNT = 100


async def main(n: int) -> None:
    conn = await asyncpg.connect(DSN)
    # Safety: refuse to wipe anything that is not the local dev database
    if "localhost" not in DSN and "127.0.0.1" not in DSN:
        raise SystemExit(f"Refusing to TRUNCATE non-local database: {DSN}")
    try:
        # Triggers are disabled only for the cleanup, never during measurement
        await conn.execute("SET session_replication_role = replica")
        await conn.execute(
            "TRUNCATE entries, transfers, idempotency_keys, accounts, api_clients "
            "RESTART IDENTITY CASCADE"
        )
        await conn.execute("SET session_replication_role = DEFAULT")
        client_id = await conn.fetchval(
            "INSERT INTO api_clients (name, api_key_hash) VALUES ('bench', 'bench') RETURNING id"
        )
        system_id = await conn.fetchval(
            "INSERT INTO accounts (client_id, currency, allow_negative) "
            "VALUES (NULL, 'USD', true) RETURNING id"
        )
        user_id = await conn.fetchval(
            "INSERT INTO accounts (client_id, currency) VALUES ($1, 'USD') RETURNING id",
            client_id,
        )

        async def deposit(i: int) -> None:
            async with conn.transaction():
                transfer_id = await conn.fetchval(
                    "INSERT INTO transfers (client_id, idempotency_key, kind) "
                    "VALUES ($1, $2, 'transfer') RETURNING id",
                    client_id,
                    f"bench-{i}",
                )
                system_balance = await conn.fetchval(
                    "UPDATE accounts SET balance = balance - $2 WHERE id = $1 RETURNING balance",
                    system_id,
                    AMOUNT,
                )
                user_balance = await conn.fetchval(
                    "UPDATE accounts SET balance = balance + $2 WHERE id = $1 RETURNING balance",
                    user_id,
                    AMOUNT,
                )
                await conn.execute(
                    "INSERT INTO entries "
                    "(transfer_id, account_id, amount, currency, balance_after) "
                    "VALUES ($1, $2, $3, 'USD', $4), ($1, $5, $6, 'USD', $7)",
                    transfer_id,
                    system_id,
                    -AMOUNT,
                    system_balance,
                    user_id,
                    AMOUNT,
                    user_balance,
                )

        for i in range(WARMUP):
            await deposit(i)

        latencies: list[float] = []
        started = time.perf_counter()
        for i in range(WARMUP, WARMUP + n):
            t0 = time.perf_counter()
            await deposit(i)
            latencies.append(time.perf_counter() - t0)
        total = time.perf_counter() - started
    finally:
        await conn.close()

    q = statistics.quantiles(latencies, n=100)
    print(f"transactions: {n}")
    print(f"throughput:   {n / total:.0f} tx/s")
    print(f"p50: {q[49] * 1000:.2f} ms   p95: {q[94] * 1000:.2f} ms   p99: {q[98] * 1000:.2f} ms")


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 2000))
