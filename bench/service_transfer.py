"""Sequential transfers through the service layer.

Same scenario as write_path_baseline.py (system account -> user account), but
through ledger.services.transfers.transfer. Usage:
uv run python bench/service_transfer.py 2000
"""

import asyncio
import sys
import time

import asyncpg
from _common import DSN, assert_local_db, report, reset_database

from ledger.db.session import SessionFactory, engine
from ledger.services.transfers import transfer

WARMUP = 100
AMOUNT = 100


async def main(n: int) -> None:
    assert_local_db()
    conn = await asyncpg.connect(DSN)
    try:
        await reset_database(conn)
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
    finally:
        await conn.close()

    async def one(i: int) -> None:
        async with SessionFactory() as session:
            await transfer(
                session,
                client_id=client_id,
                idempotency_key=f"bench-{i}",
                from_account_id=system_id,
                to_account_id=user_id,
                amount=AMOUNT,
            )

    for i in range(WARMUP):
        await one(i)

    latencies: list[float] = []
    started = time.perf_counter()
    for i in range(WARMUP, WARMUP + n):
        t0 = time.perf_counter()
        await one(i)
        latencies.append(time.perf_counter() - t0)
    total = time.perf_counter() - started
    await engine.dispose()
    report(n, total, latencies)


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 2000))
