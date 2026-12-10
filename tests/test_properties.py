"""Property-based tests: random operations checked against a simple model.

Hypothesis is synchronous, so all examples of this module share one asyncio
Runner (one event loop) and one engine.

Profiles: HYPOTHESIS_PROFILE=dev (default) or thorough.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Coroutine, Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from hypothesis import HealthCheck, event, given, settings
from hypothesis import strategies as st
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from ledger.domain.errors import (
    AccountNotFound,
    CurrencyMismatch,
    InsufficientFunds,
    InvalidAmount,
    LedgerError,
    SameAccountTransfer,
)
from ledger.services.accounts import create_account
from ledger.services.reconciliation import check_invariants
from ledger.services.transfers import TransferResult, transfer
from tests.service_helpers import (
    Factory,
    Job,
    fund,
    run_parallel,
    seed_account,
    seed_client,
    seed_system_account,
    transfer_job,
)

PROFILE = os.environ.get("HYPOTHESIS_PROFILE", "dev")
SEQUENTIAL_EXAMPLES = 300 if PROFILE == "thorough" else 50
PARALLEL_EXAMPLES = 60 if PROFILE == "thorough" else 20

# (currency, is_system). Index 8 in the strategies means "account that does not exist".
ACCOUNT_SPECS: list[tuple[str, bool]] = [
    ("USD", True),
    ("EUR", True),
    ("USD", False),
    ("USD", False),
    ("USD", False),
    ("USD", False),
    ("EUR", False),
    ("EUR", False),
]
MISSING_INDEX = len(ACCOUNT_SPECS)
MISSING_ID = 9_999_999


@dataclass(frozen=True)
class PropertyEnv:
    runner: asyncio.Runner
    factory: Factory

    def run[T](self, coro: Coroutine[Any, Any, T]) -> T:
        return self.runner.run(coro)


async def reset_tables(factory: Factory) -> None:
    async with factory() as session:
        await session.execute(text("SET LOCAL session_replication_role = replica"))
        await session.execute(
            text(
                "TRUNCATE entries, transfers, idempotency_keys, accounts, api_clients "
                "RESTART IDENTITY CASCADE"
            )
        )
        await session.commit()


@pytest.fixture(scope="module")
def env(database_url: str) -> Iterator[PropertyEnv]:
    # loop_factory: do not touch the global event loop used by other tests.
    runner = asyncio.Runner(loop_factory=asyncio.new_event_loop)
    engine = create_async_engine(database_url, pool_size=60, max_overflow=0)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield PropertyEnv(runner, factory)
    finally:
        runner.run(reset_tables(factory))
        runner.run(engine.dispose())
        runner.close()


# ---------------------------------------------------------------- the model


@dataclass
class ModelAccount:
    currency: str
    balance: int
    allow_negative: bool


def model_transfer(
    accounts: dict[int, ModelAccount], src: int, dst: int, amount: int
) -> type[LedgerError] | None:
    """Same rules and the same check order as services.transfers.transfer."""
    if amount <= 0:
        return InvalidAmount
    if src == dst:
        return SameAccountTransfer
    if src not in accounts or dst not in accounts:
        return AccountNotFound
    source, target = accounts[src], accounts[dst]
    if source.currency != target.currency:
        return CurrencyMismatch
    if not source.allow_negative and source.balance < amount:
        return InsufficientFunds
    source.balance -= amount
    target.balance += amount
    return None


async def db_balances(factory: Factory) -> dict[int, int]:
    async with factory() as session:
        rows = (await session.execute(text("SELECT id, balance FROM accounts"))).all()
    return {int(row[0]): int(row[1]) for row in rows}


async def stale_balance_after(factory: Factory) -> list[int]:
    """Accounts whose latest entry has a balance_after that differs from the balance."""
    async with factory() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT a.id FROM accounts a JOIN LATERAL ("
                    "SELECT e.balance_after FROM entries e "
                    "WHERE e.account_id = a.id ORDER BY e.id DESC LIMIT 1"
                    ") last ON true WHERE last.balance_after <> a.balance ORDER BY a.id"
                )
            )
        ).all()
    return [int(row[0]) for row in rows]


def resolve(pool: list[int], index: int) -> int:
    return pool[index] if index < len(pool) else MISSING_ID


# ------------------------------------------------- test 1: sequential vs model

# (source index, destination index, raw amount, amount mode)
Op = tuple[int, int, int, str]

AMOUNTS = st.one_of(st.integers(-10, 0), st.integers(1, 600), st.integers(600, 5000))
# "full" sends the entire current balance of the source and "over" one unit more:
# random amounts almost never hit the funds-check boundary.
MODES = st.sampled_from(["raw", "raw", "full", "over"])
OPS = st.lists(
    st.tuples(st.integers(0, MISSING_INDEX), st.integers(0, MISSING_INDEX), AMOUNTS, MODES),
    min_size=1,
    max_size=30,
)
# Starting balances of the six regular accounts (indices 2..7), funded from system accounts.
FUNDING = st.lists(st.integers(0, 1000), min_size=6, max_size=6)


def pick_amount(accounts: dict[int, ModelAccount], src: int, raw: int, mode: str) -> int:
    account = accounts.get(src)
    if mode == "raw" or account is None or account.balance <= 0:
        return raw
    return account.balance if mode == "full" else account.balance + 1


async def run_sequential_scenario(factory: Factory, funding: list[int], ops: list[Op]) -> None:
    await reset_tables(factory)
    client_id = await seed_client(factory)

    model: dict[int, ModelAccount] = {}
    pool: list[int] = []
    async with factory() as session:
        for currency, is_system in ACCOUNT_SPECS:
            account = await create_account(
                session,
                client_id=None if is_system else client_id,
                currency=currency,
                allow_negative=is_system,
            )
            pool.append(account.id)
            model[account.id] = ModelAccount(currency, 0, is_system)

    for offset, balance in enumerate(funding):
        index = offset + 2  # regular accounts come after the two system ones
        if balance == 0:
            continue
        system_id = pool[0 if ACCOUNT_SPECS[index][0] == "USD" else 1]
        assert model_transfer(model, system_id, pool[index], balance) is None
        async with factory() as session:
            await transfer(
                session,
                client_id=client_id,
                idempotency_key=f"fund-{index}",
                from_account_id=system_id,
                to_account_id=pool[index],
                amount=balance,
            )

    for step, (src_index, dst_index, raw_amount, mode) in enumerate(ops):
        src = resolve(pool, src_index)
        dst = resolve(pool, dst_index)
        amount = pick_amount(model, src, raw_amount, mode)
        if amount != raw_amount:
            event(f"boundary={mode}")
        expected_error = model_transfer(model, src, dst, amount)
        event(f"outcome={expected_error.__name__ if expected_error else 'ok'}")

        try:
            async with factory() as session:
                result = await transfer(
                    session,
                    client_id=client_id,
                    idempotency_key=f"op-{step}",
                    from_account_id=src,
                    to_account_id=dst,
                    amount=amount,
                )
        except LedgerError as exc:
            assert type(exc) is expected_error, (
                f"step {step} ({src}->{dst}, {amount}): model expected "
                f"{expected_error}, service raised {type(exc).__name__}"
            )
        else:
            assert expected_error is None, (
                f"step {step} ({src}->{dst}, {amount}): model expected "
                f"{expected_error.__name__ if expected_error else None}, service accepted"
            )
            assert result.from_balance == model[src].balance
            assert result.to_balance == model[dst].balance

        expected_balances = {account_id: acc.balance for account_id, acc in model.items()}
        assert await db_balances(factory) == expected_balances, f"balances differ at step {step}"

    async with factory() as session:
        assert await check_invariants(session) == []
    assert await stale_balance_after(factory) == []


@settings(
    max_examples=SEQUENTIAL_EXAMPLES,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
@given(funding=FUNDING, ops=OPS)
def test_service_matches_model(env: PropertyEnv, funding: list[int], ops: list[Op]) -> None:
    env.run(run_sequential_scenario(env.factory, funding, ops))


# ------------------------------------------------ test 2: parallel batches

PARALLEL_TRANSFERS = st.lists(
    st.tuples(st.integers(0, 5), st.integers(0, 5), st.integers(1, 600)),
    min_size=5,
    max_size=40,
)


async def run_parallel_scenario(
    factory: Factory, balances: list[int], transfers: list[tuple[int, int, int]]
) -> None:
    await reset_tables(factory)
    client_id = await seed_client(factory)
    system = await seed_system_account(factory)
    accounts = [await seed_account(factory, client_id) for _ in balances]
    for account, balance in zip(accounts, balances, strict=True):
        await fund(factory, client_id, system, account, balance)
    expected = dict(zip(accounts, balances, strict=True))

    jobs: list[Job] = []
    planned: list[tuple[int, int, int]] = []
    for i, (src_index, dst_index, amount) in enumerate(transfers):
        src = accounts[src_index % len(accounts)]
        dst = accounts[dst_index % len(accounts)]
        jobs.append(transfer_job(client_id, f"p-{i}", src, dst, amount))
        planned.append((src, dst, amount))

    results = await run_parallel(factory, jobs)

    accepted = 0
    for (src, dst, amount), result in zip(planned, results, strict=True):
        if isinstance(result, TransferResult):
            accepted += 1
            expected[src] -= amount
            expected[dst] += amount
        else:
            assert isinstance(result, (InsufficientFunds, SameAccountTransfer)), (
                f"unexpected outcome {result!r} for {src}->{dst}, {amount}"
            )
    event(f"accepted={accepted}/{len(jobs)}")

    balances_now = await db_balances(factory)
    assert {account: balances_now[account] for account in accounts} == expected
    async with factory() as session:
        assert await check_invariants(session) == []
    assert await stale_balance_after(factory) == []


@pytest.mark.concurrency
@settings(
    max_examples=PARALLEL_EXAMPLES,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
@given(
    balances=st.lists(st.integers(1, 1000), min_size=3, max_size=6),
    transfers=PARALLEL_TRANSFERS,
)
def test_parallel_batches_keep_invariants(
    env: PropertyEnv, balances: list[int], transfers: list[tuple[int, int, int]]
) -> None:
    env.run(run_parallel_scenario(env.factory, balances, transfers))
