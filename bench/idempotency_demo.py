"""Concurrent requests that carry the same idempotency key.

Usage: uv run python bench/idempotency_demo.py [concurrency=20]

Works on code with and without the idempotency layer (the `replayed` flag is read
with getattr), so the same script gives the "before" and the "after" numbers.
"""

import asyncio
import sys
import time
from collections import Counter

import asyncpg
from _common import DSN, assert_local_db, reset_database
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ledger.config import settings
from ledger.services.transfers import TransferResult, transfer

AMOUNT = 100
INITIAL = 1_000_000
KEY = "same-key"


async def main(n: int) -> None:
    assert_local_db()
    conn = await asyncpg.connect(DSN)
    engine = create_async_engine(settings.database_url, pool_size=n, max_overflow=0)
    try:
        await reset_database(conn)
        client_id = await conn.fetchval(
            "INSERT INTO api_clients (name, api_key_hash) VALUES ('idem', 'idem') RETURNING id"
        )
        source = await conn.fetchval(
            "INSERT INTO accounts (client_id, currency, balance) "
            "VALUES ($1, 'USD', $2) RETURNING id",
            client_id,
            INITIAL,
        )
        target = await conn.fetchval(
            "INSERT INTO accounts (client_id, currency) VALUES ($1, 'USD') RETURNING id",
            client_id,
        )

        factory = async_sessionmaker(engine, expire_on_commit=False)
        barrier = asyncio.Barrier(n)
        marks: list[float] = []

        async def worker() -> object:
            async with factory() as session:
                await session.connection()
                await barrier.wait()
                marks.append(time.perf_counter())
                try:
                    return await transfer(
                        session,
                        client_id=client_id,
                        idempotency_key=KEY,
                        from_account_id=source,
                        to_account_id=target,
                        amount=AMOUNT,
                    )
                except Exception as exc:
                    return exc

        results = await asyncio.gather(*(worker() for _ in range(n)))
        elapsed = time.perf_counter() - min(marks)

        transfers_in_db = await conn.fetchval(
            "SELECT count(*) FROM transfers WHERE idempotency_key = $1", KEY
        )
        source_balance = await conn.fetchval("SELECT balance FROM accounts WHERE id = $1", source)
    finally:
        await engine.dispose()
        await conn.close()

    successes = [r for r in results if isinstance(r, TransferResult)]
    replayed = sum(1 for r in successes if getattr(r, "replayed", False))
    print(f"concurrency: {n}, same key, same body, amount {AMOUNT}")
    print(f"results: {dict(Counter(type(r).__name__ for r in results))}")
    print(f"replayed responses: {replayed}")
    print(f"distinct transfer ids among successes: {len({r.transfer_id for r in successes})}")
    print(f"transfers with this key in the database: {transfers_in_db}")
    print(f"balance of source: {source_balance} (one transfer would leave {INITIAL - AMOUNT})")
    print(f"time from release to the last response: {elapsed * 1000:.0f} ms")


if __name__ == "__main__":
    concurrency = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    if concurrency > 150:
        raise SystemExit("concurrency above 150 exceeds the configured max_connections")
    asyncio.run(main(concurrency))
