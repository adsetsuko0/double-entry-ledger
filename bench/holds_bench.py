"""Sequential cost of holds compared with plain transfers.

Usage: uv run python bench/holds_bench.py [n=1000]
Four phases, n operations each, sequential, a new session per operation:
1. transfers system -> user (this also funds the user account)
2. holds user -> merchant
3. captures of those holds
4. a second set of holds, then voids of them
Ends with a full reconciliation of the data created by the run.
"""

import asyncio
import sys
import time
from collections.abc import Awaitable, Callable

import asyncpg
from _common import DSN, assert_local_db, report, reset_database

from ledger.db.session import SessionFactory, engine
from ledger.services.holds import capture_hold, create_hold, void_hold
from ledger.services.reconciliation import reconcile
from ledger.services.transfers import transfer

TRANSFER_AMOUNT = 100
HOLD_AMOUNT = 10


async def main(n: int) -> None:
    assert_local_db()
    conn = await asyncpg.connect(DSN)
    try:
        await reset_database(conn)
        client_id = await conn.fetchval(
            "INSERT INTO api_clients (name, api_key_hash) VALUES ('holds', 'holds') RETURNING id"
        )
        system_id = await conn.fetchval(
            "INSERT INTO accounts (client_id, currency, allow_negative) "
            "VALUES (NULL, 'USD', true) RETURNING id"
        )
        user_id = await conn.fetchval(
            "INSERT INTO accounts (client_id, currency) VALUES ($1, 'USD') RETURNING id",
            client_id,
        )
        merchant_id = await conn.fetchval(
            "INSERT INTO accounts (client_id, currency) VALUES ($1, 'USD') RETURNING id",
            client_id,
        )
    finally:
        await conn.close()

    async def do_transfer(key: str) -> int:
        async with SessionFactory() as session:
            result = await transfer(
                session,
                client_id=client_id,
                idempotency_key=key,
                from_account_id=system_id,
                to_account_id=user_id,
                amount=TRANSFER_AMOUNT,
            )
        return result.transfer_id

    async def do_hold(key: str) -> int:
        async with SessionFactory() as session:
            result = await create_hold(
                session,
                client_id=client_id,
                idempotency_key=key,
                source_account_id=user_id,
                destination_account_id=merchant_id,
                amount=HOLD_AMOUNT,
            )
        return result.hold_id

    async def do_capture(key: str, hold_id: int) -> int:
        async with SessionFactory() as session:
            result = await capture_hold(
                session, client_id=client_id, idempotency_key=key, hold_id=hold_id
            )
        return result.transfer_id

    async def do_void(key: str, hold_id: int) -> int:
        async with SessionFactory() as session:
            result = await void_hold(
                session, client_id=client_id, idempotency_key=key, hold_id=hold_id
            )
        return result.transfer_id

    async def phase(title: str, op: Callable[[int], Awaitable[int]]) -> list[int]:
        print(f"{title}:")
        outputs: list[int] = []
        latencies: list[float] = []
        started = time.perf_counter()
        for i in range(n):
            t0 = time.perf_counter()
            outputs.append(await op(i))
            latencies.append(time.perf_counter() - t0)
        report(n, time.perf_counter() - started, latencies)
        print()
        return outputs

    # warm-up of every code path (not measured)
    for i in range(100):
        await do_transfer(f"warm-t-{i}")
    for i in range(100):
        await do_capture(f"warm-c-{i}", await do_hold(f"warm-h-{i}"))
        await do_void(f"warm-v-{i}", await do_hold(f"warm-h2-{i}"))

    await phase("transfers (system -> user)", lambda i: do_transfer(f"t-{i}"))
    holds = await phase("holds (user -> merchant)", lambda i: do_hold(f"h-{i}"))
    await phase("captures of those holds", lambda i: do_capture(f"c-{i}", holds[i]))
    holds2 = await phase("holds (second set)", lambda i: do_hold(f"h2-{i}"))
    await phase("voids of the second set", lambda i: do_void(f"v-{i}", holds2[i]))

    async with SessionFactory() as session:
        final = await reconcile(session)
    print(f"reconciliation of the data created by the run: ok={final.ok}")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 1000))
