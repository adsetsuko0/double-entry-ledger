"""Cost of a replayed request compared with the first execution.

Usage: uv run python bench/idempotency_replay.py [n=1000]

Phase 1 executes n distinct transfers (first execution). Phase 2 sends the same
n requests again with the same keys (replays). Sequential, one session per request.
"""

import asyncio
import sys
import time

import asyncpg
from _common import DSN, assert_local_db, report, reset_database

from ledger.db.session import SessionFactory, engine
from ledger.services.transfers import transfer

AMOUNT = 100


async def main(n: int) -> None:
    assert_local_db()
    conn = await asyncpg.connect(DSN)
    try:
        await reset_database(conn)
        client_id = await conn.fetchval(
            "INSERT INTO api_clients (name, api_key_hash) VALUES ('replay', 'replay') RETURNING id"
        )
        system_id = await conn.fetchval(
            "INSERT INTO accounts (client_id, currency, allow_negative) "
            "VALUES (NULL, 'USD', true) RETURNING id"
        )
        user_id = await conn.fetchval(
            "INSERT INTO accounts (client_id, currency) VALUES ($1, 'USD') RETURNING id",
            client_id,
        )
    finally:
        await conn.close()

    async def one(i: int) -> bool:
        async with SessionFactory() as session:
            result = await transfer(
                session,
                client_id=client_id,
                idempotency_key=f"replay-{i}",
                from_account_id=system_id,
                to_account_id=user_id,
                amount=AMOUNT,
            )
        return result.replayed

    # warm-up with keys that are not used afterwards
    for i in range(n, n + 100):
        await one(i)

    print("first execution:")
    latencies: list[float] = []
    started = time.perf_counter()
    for i in range(n):
        t0 = time.perf_counter()
        replayed = await one(i)
        latencies.append(time.perf_counter() - t0)
        if replayed:
            raise SystemExit(f"request {i} was unexpectedly a replay")
    report(n, time.perf_counter() - started, latencies)

    print("\nreplay of the same requests:")
    latencies = []
    replays = 0
    started = time.perf_counter()
    for i in range(n):
        t0 = time.perf_counter()
        replayed = await one(i)
        latencies.append(time.perf_counter() - t0)
        replays += replayed
    report(n, time.perf_counter() - started, latencies)
    print(f"replayed responses: {replays} of {n}")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 1000))
