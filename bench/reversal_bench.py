"""Sequential cost of reversing transfers compared with creating them.

Usage: uv run python bench/reversal_bench.py [n=1000]
Phase 1 creates n transfers (system -> user); phase 2 reverses each of them.
Sequential, a new session per operation.
"""

import asyncio
import sys
import time

import asyncpg
from _common import DSN, assert_local_db, report, reset_database

from ledger.db.session import SessionFactory, engine
from ledger.services.reversals import reverse_transfer
from ledger.services.transfers import transfer

AMOUNT = 100


async def main(n: int) -> None:
    assert_local_db()
    conn = await asyncpg.connect(DSN)
    try:
        await reset_database(conn)
        client_id = await conn.fetchval(
            "INSERT INTO api_clients (name, api_key_hash) VALUES ('rev', 'rev') RETURNING id"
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

    async def make(key: str) -> int:
        async with SessionFactory() as session:
            result = await transfer(
                session,
                client_id=client_id,
                idempotency_key=key,
                from_account_id=system_id,
                to_account_id=user_id,
                amount=AMOUNT,
            )
        return result.transfer_id

    async def undo(key: str, transfer_id: int) -> None:
        async with SessionFactory() as session:
            await reverse_transfer(
                session, client_id=client_id, idempotency_key=key, transfer_id=transfer_id
            )

    # warm-up of both code paths (not measured)
    for i in range(100):
        await undo(f"warm-rev-{i}", await make(f"warm-{i}"))

    print("transfers:")
    ids: list[int] = []
    latencies: list[float] = []
    started = time.perf_counter()
    for i in range(n):
        t0 = time.perf_counter()
        ids.append(await make(f"bench-{i}"))
        latencies.append(time.perf_counter() - t0)
    report(n, time.perf_counter() - started, latencies)

    print("\nreversals of the same transfers:")
    latencies = []
    started = time.perf_counter()
    for i, transfer_id in enumerate(ids):
        t0 = time.perf_counter()
        await undo(f"bench-rev-{i}", transfer_id)
        latencies.append(time.perf_counter() - t0)
    report(n, time.perf_counter() - started, latencies)

    conn = await asyncpg.connect(DSN)
    try:
        balance = await conn.fetchval("SELECT balance FROM accounts WHERE id = $1", user_id)
    finally:
        await conn.close()
    print(f"balance of the user account after all reversals: {balance} (expected 0)")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 1000))
