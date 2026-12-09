"""Opposite concurrent transfers: how often does PostgreSQL detect a deadlock?

Usage:
  uv run python bench/deadlock_demo.py <unordered|ordered|service> [pairs=20] [rounds=50]

unordered: locks rows in argument order (the bug)
ordered:   locks rows in ascending id order (raw SQL)
service:   the real ledger.services.transfers.transfer

Each round starts pairs*2 transfers at once behind a barrier; every pair is
A->B plus B->A. deadlock_timeout is lowered to 100 ms for the database during
the run and restored afterwards.
"""

import asyncio
import sys
from collections import Counter
from collections.abc import Coroutine
from typing import Any

import asyncpg
from _common import DSN, assert_local_db, reset_database
from asyncpg.pool import PoolConnectionProxy
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ledger.config import settings
from ledger.services.transfers import transfer

AMOUNT = 1
START_BALANCE = 1_000_000


async def setup(conn: asyncpg.Connection, pairs: int) -> tuple[int, list[tuple[int, int]]]:
    await reset_database(conn)
    client_id = await conn.fetchval(
        "INSERT INTO api_clients (name, api_key_hash) VALUES ('dl', 'dl') RETURNING id"
    )
    accounts: list[tuple[int, int]] = []
    for _ in range(pairs):
        ids: list[int] = []
        for _ in range(2):
            ids.append(
                await conn.fetchval(
                    "INSERT INTO accounts (client_id, currency, balance) "
                    "VALUES ($1, 'USD', $2) RETURNING id",
                    client_id,
                    START_BALANCE,
                )
            )
        accounts.append((ids[0], ids[1]))
    return client_id, accounts


async def raw_transfer(
    conn: asyncpg.Connection | PoolConnectionProxy,
    source_id: int,
    target_id: int,
    amount: int,
    ordered: bool,
) -> None:
    first, second = sorted((source_id, target_id)) if ordered else (source_id, target_id)
    async with conn.transaction():
        await conn.fetchval("SELECT balance FROM accounts WHERE id = $1 FOR UPDATE", first)
        await conn.fetchval("SELECT balance FROM accounts WHERE id = $1 FOR UPDATE", second)
        await conn.execute(
            "UPDATE accounts SET balance = balance - $1 WHERE id = $2",
            amount,
            source_id,
        )
        await conn.execute(
            "UPDATE accounts SET balance = balance + $1 WHERE id = $2",
            amount,
            target_id,
        )


async def run_raw(accounts: list[tuple[int, int]], rounds: int, ordered: bool) -> Counter[str]:
    n = len(accounts) * 2
    pool = await asyncpg.create_pool(DSN, min_size=n, max_size=n)
    results: Counter[str] = Counter()

    async def worker(
        conn: PoolConnectionProxy,
        src: int,
        dst: int,
        barrier: asyncio.Barrier,
    ) -> str:
        await barrier.wait()
        try:
            await raw_transfer(conn, src, dst, AMOUNT, ordered)
        except asyncpg.exceptions.DeadlockDetectedError:
            return "deadlock"
        except Exception as exc:
            return f"error:{type(exc).__name__}"
        return "ok"

    try:
        for _ in range(rounds):
            barrier = asyncio.Barrier(n)
            conns = [await pool.acquire() for _ in range(n)]
            try:
                tasks: list[Coroutine[Any, Any, str]] = []
                for k, (a, b) in enumerate(accounts):
                    tasks.append(worker(conns[2 * k], a, b, barrier))
                    tasks.append(worker(conns[2 * k + 1], b, a, barrier))
                results.update(await asyncio.gather(*tasks))
            finally:
                for c in conns:
                    await pool.release(c)
    finally:
        await pool.close()
    return results


async def run_service(client_id: int, accounts: list[tuple[int, int]], rounds: int) -> Counter[str]:
    n = len(accounts) * 2
    engine = create_async_engine(settings.database_url, pool_size=n, max_overflow=0)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    results: Counter[str] = Counter()

    async def worker(key: str, src: int, dst: int, barrier: asyncio.Barrier) -> str:
        async with factory() as session:
            await session.connection()
            await barrier.wait()
            try:
                await transfer(
                    session,
                    client_id=client_id,
                    idempotency_key=key,
                    from_account_id=src,
                    to_account_id=dst,
                    amount=AMOUNT,
                )
            except Exception as exc:
                if "deadlock detected" in str(exc):
                    return "deadlock"
                return f"error:{type(exc).__name__}"
            return "ok"

    try:
        for r in range(rounds):
            barrier = asyncio.Barrier(n)
            tasks: list[Coroutine[Any, Any, str]] = []
            for k, (a, b) in enumerate(accounts):
                tasks.append(worker(f"dl-{r}-{k}-ab", a, b, barrier))
                tasks.append(worker(f"dl-{r}-{k}-ba", b, a, barrier))
            results.update(await asyncio.gather(*tasks))
    finally:
        await engine.dispose()
    return results


async def main(mode: str, pairs: int, rounds: int) -> None:
    assert_local_db()
    conn = await asyncpg.connect(DSN)
    database = await conn.fetchval("SELECT current_database()")
    try:
        client_id, accounts = await setup(conn, pairs)
        total_before = await conn.fetchval("SELECT SUM(balance) FROM accounts")
        await conn.execute(f"ALTER DATABASE \"{database}\" SET deadlock_timeout = '100ms'")
        try:
            if mode == "service":
                results = await run_service(client_id, accounts, rounds)
            else:
                results = await run_raw(accounts, rounds, ordered=(mode == "ordered"))
        finally:
            await conn.execute(f'ALTER DATABASE "{database}" RESET deadlock_timeout')
        total_after = await conn.fetchval("SELECT SUM(balance) FROM accounts")
    finally:
        await conn.close()

    total = sum(results.values())
    deadlocks = results.get("deadlock", 0)
    print(f"mode: {mode}, pairs: {pairs}, rounds: {rounds}, transfers: {total}")
    print(f"results: {dict(results)}")
    print(f"deadlocks: {deadlocks} ({100 * deadlocks / total:.1f}%)")
    print(f"sum of balances before/after: {total_before} / {total_after}")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "unordered"
    if mode not in ("unordered", "ordered", "service"):
        raise SystemExit("mode must be unordered, ordered or service")
    pairs = int(sys.argv[2]) if len(sys.argv) > 2 else 20
    rounds = int(sys.argv[3]) if len(sys.argv) > 3 else 50
    if pairs * 2 > 150:
        raise SystemExit("too many connections: pairs*2 must not exceed 150")
    asyncio.run(main(mode, pairs, rounds))
