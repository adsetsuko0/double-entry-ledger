"""Concurrent transfers from one account: naive (no locks) vs service (ordered locks).

Usage: uv run python bench/race_demo.py <naive|locked> [concurrency, default 50]

Account A starts with half of the money requested in total, so a correct
implementation completes exactly concurrency/2 transfers and rejects the rest.
"""

import asyncio
import sys
from collections import Counter

import asyncpg
from _common import DSN, assert_local_db, reset_database
from naive_transfer import naive_transfer
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ledger.config import settings
from ledger.domain.errors import InsufficientFunds
from ledger.services.transfers import transfer

AMOUNT = 100


async def setup(conn: asyncpg.Connection, initial: int) -> tuple[int, int, int]:
    await reset_database(conn)
    client_id = await conn.fetchval(
        "INSERT INTO api_clients (name, api_key_hash) VALUES ('race', 'race') RETURNING id"
    )
    a = await conn.fetchval(
        "INSERT INTO accounts (client_id, currency, balance) VALUES ($1, 'USD', $2) RETURNING id",
        client_id,
        initial,
    )
    b = await conn.fetchval(
        "INSERT INTO accounts (client_id, currency) VALUES ($1, 'USD') RETURNING id", client_id
    )
    return client_id, a, b


async def run_naive(n: int, client_id: int, a: int, b: int) -> list[str]:
    pool = await asyncpg.create_pool(DSN, min_size=n, max_size=n)
    barrier = asyncio.Barrier(n)

    async def worker(i: int) -> str:
        async with pool.acquire() as conn:
            await barrier.wait()
            try:
                await naive_transfer(
                    conn,
                    client_id=client_id,
                    idempotency_key=f"race-{i}",
                    from_account_id=a,
                    to_account_id=b,
                    amount=AMOUNT,
                )
            except InsufficientFunds:
                return "rejected"
            except Exception as exc:
                return f"error:{type(exc).__name__}"
            return "ok"

    try:
        return await asyncio.gather(*(worker(i) for i in range(n)))
    finally:
        await pool.close()


async def run_locked(n: int, client_id: int, a: int, b: int) -> list[str]:
    engine = create_async_engine(settings.database_url, pool_size=n, max_overflow=0)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    barrier = asyncio.Barrier(n)

    async def worker(i: int) -> str:
        async with factory() as session:
            await session.connection()
            await barrier.wait()
            try:
                await transfer(
                    session,
                    client_id=client_id,
                    idempotency_key=f"race-{i}",
                    from_account_id=a,
                    to_account_id=b,
                    amount=AMOUNT,
                )
            except InsufficientFunds:
                return "rejected"
            except Exception as exc:
                return f"error:{type(exc).__name__}"
            return "ok"

    try:
        return await asyncio.gather(*(worker(i) for i in range(n)))
    finally:
        await engine.dispose()


async def main(mode: str, n: int) -> None:
    assert_local_db()
    initial = n * AMOUNT // 2
    conn = await asyncpg.connect(DSN)
    try:
        client_id, a, b = await setup(conn, initial)
        runner = run_naive if mode == "naive" else run_locked
        results = await runner(n, client_id, a, b)

        balance_a = await conn.fetchval("SELECT balance FROM accounts WHERE id = $1", a)
        balance_b = await conn.fetchval("SELECT balance FROM accounts WHERE id = $1", b)
        entries_a = await conn.fetchval(
            "SELECT COALESCE(SUM(amount), 0) FROM entries WHERE account_id = $1", a
        )
    finally:
        await conn.close()

    expected_a = initial + entries_a
    print(f"mode: {mode}, concurrency: {n}, initial balance of A: {initial}")
    print(f"results: {dict(Counter(results))}")
    print(f"balance A: {balance_a}, balance B: {balance_b}")
    print(f"expected balance A (initial + sum of entries): {expected_a}")
    print(f"discrepancy (balance - expected): {balance_a - expected_a}")
    print(f"money moved out beyond the initial balance: {max(0, -entries_a - initial)}")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "naive"
    if mode not in ("naive", "locked"):
        raise SystemExit("mode must be 'naive' or 'locked'")
    concurrency = int(sys.argv[2]) if len(sys.argv) > 2 else 50
    if concurrency > 150:
        raise SystemExit("concurrency above 150 exceeds the configured max_connections")
    asyncio.run(main(mode, concurrency))
