from __future__ import annotations

import asyncio
import os
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ledger.services.reversals import reverse_transfer
from ledger.services.transfers import TransferResult, transfer

Factory = async_sessionmaker[AsyncSession]
Job = Callable[[AsyncSession], Awaitable[object]]


async def seed_client(factory: Factory) -> int:
    async with factory() as session:
        value = (
            await session.execute(
                text("INSERT INTO api_clients (name, api_key_hash) VALUES ('c', 'h') RETURNING id")
            )
        ).scalar_one()
        await session.commit()
    return int(value)


async def seed_account(
    factory: Factory, client_id: int | None, *, allow_negative: bool = False
) -> int:
    """Create an account with a zero balance (money arrives only through transfers)."""
    async with factory() as session:
        value = (
            await session.execute(
                text(
                    "INSERT INTO accounts (client_id, currency, allow_negative) "
                    "VALUES (:c, 'USD', :neg) RETURNING id"
                ),
                {"c": client_id, "neg": allow_negative},
            )
        ).scalar_one()
        await session.commit()
    return int(value)


async def seed_system_account(factory: Factory) -> int:
    return await seed_account(factory, None, allow_negative=True)


async def fund(
    factory: Factory, client_id: int, system_id: int, account_id: int, amount: int
) -> None:
    """Move money from the system account, so all invariants stay exact."""
    async with factory() as session:
        await transfer(
            session,
            client_id=client_id,
            idempotency_key=f"fund-{account_id}",
            from_account_id=system_id,
            to_account_id=account_id,
            amount=amount,
        )


async def balance_of(factory: Factory, account_id: int) -> int:
    async with factory() as session:
        value = (
            await session.execute(
                text("SELECT balance FROM accounts WHERE id = :id"), {"id": account_id}
            )
        ).scalar_one()
    return int(value)


def transfer_job(client_id: int, key: str, src: int, dst: int, amount: int) -> Job:
    async def job(session: AsyncSession) -> TransferResult:
        return await transfer(
            session,
            client_id=client_id,
            idempotency_key=key,
            from_account_id=src,
            to_account_id=dst,
            amount=amount,
        )

    return job


async def dump_diagnostics(factory: Factory, stages: dict[str, int]) -> None:
    """Print what PostgreSQL is doing while the parallel jobs are stuck."""
    async with factory() as session:
        groups = (
            await session.execute(
                text(
                    "SELECT state, wait_event_type, wait_event, count(*), "
                    "max(now() - xact_start), min(left(query, 80)) "
                    "FROM pg_stat_activity "
                    "WHERE datname = current_database() AND pid <> pg_backend_pid() "
                    "GROUP BY state, wait_event_type, wait_event ORDER BY count(*) DESC"
                )
            )
        ).all()
        blocked = (
            await session.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE cardinality(pg_blocking_pids(pid)) > 0"
                )
            )
        ).scalar_one()
        ungranted = (
            await session.execute(text("SELECT count(*) FROM pg_locks WHERE NOT granted"))
        ).scalar_one()
    print("\n=== PARALLEL JOBS STUCK: diagnostics ===")
    print(f"stages: {stages}")
    print(f"blocked backends: {blocked}, ungranted locks: {ungranted}")
    for row in groups:
        print(
            f"state={row[0]} wait={row[1]}/{row[2]} "
            f"count={row[3]} oldest_xact={row[4]} q={row[5]!r}"
        )


async def watchdog(factory: Factory, stages: dict[str, int], delay: float) -> None:
    await asyncio.sleep(delay)
    await dump_diagnostics(factory, stages)


async def run_parallel(factory: Factory, jobs: Sequence[Job]) -> list[object]:
    """Run all jobs at the same moment. Each job gets its own session and connection."""
    timeout = float(os.environ.get("PARALLEL_TIMEOUT", "120"))
    barrier = asyncio.Barrier(len(jobs))
    stages = {"started": 0, "at_barrier": 0, "released": 0, "done": 0}

    async def run(job: Job) -> object:
        stages["started"] += 1
        async with factory() as session:
            stages["at_barrier"] += 1
            await barrier.wait()
            stages["released"] += 1
            result = await job(session)
            stages["done"] += 1
            return result

    guard = asyncio.create_task(watchdog(factory, stages, max(timeout - 10, 1)))
    try:
        async with asyncio.timeout(timeout):
            return await asyncio.gather(*(run(job) for job in jobs), return_exceptions=True)
    finally:
        guard.cancel()


def summary(results: Sequence[object]) -> dict[str, int]:
    return dict(Counter(type(r).__name__ for r in results))


def reverse_job(client_id: int, key: str, transfer_id: int) -> Job:
    async def job(session: AsyncSession) -> TransferResult:
        return await reverse_transfer(
            session, client_id=client_id, idempotency_key=key, transfer_id=transfer_id
        )

    return job
