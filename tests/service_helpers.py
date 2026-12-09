from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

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


async def run_parallel(factory: Factory, jobs: Sequence[Job]) -> list[object]:
    """Run all jobs at the same moment. Each job gets its own session and connection."""

    barrier = asyncio.Barrier(len(jobs))

    async def run(job: Job) -> object:
        async with factory() as session:
            await barrier.wait()
            return await job(session)

    async with asyncio.timeout(120):
        return await asyncio.gather(*(run(job) for job in jobs), return_exceptions=True)


def summary(results: Sequence[object]) -> dict[str, int]:
    return dict(Counter(type(r).__name__ for r in results))
