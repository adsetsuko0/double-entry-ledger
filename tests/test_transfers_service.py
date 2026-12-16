from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ledger.domain.errors import (
    AccountNotFound,
    CurrencyMismatch,
    InsufficientFunds,
    InvalidAmount,
    SameAccountTransfer,
)
from ledger.services import transfers as transfers_module
from ledger.services.transfers import transfer

Factory = async_sessionmaker[AsyncSession]


async def seed_client(factory: Factory) -> int:
    async with factory() as session:
        client_id = (
            await session.execute(
                text("INSERT INTO api_clients (name, api_key_hash) VALUES ('c', 'h') RETURNING id")
            )
        ).scalar_one()
        await session.commit()
    return int(client_id)


async def seed_account(
    factory: Factory,
    client_id: int | None,
    *,
    currency: str = "USD",
    balance: int = 0,
    allow_negative: bool = False,
) -> int:
    async with factory() as session:
        account_id = (
            await session.execute(
                text(
                    "INSERT INTO accounts (client_id, currency, balance, allow_negative) "
                    "VALUES (:c, :cur, :bal, :neg) RETURNING id"
                ),
                {"c": client_id, "cur": currency, "bal": balance, "neg": allow_negative},
            )
        ).scalar_one()
        await session.commit()
    return int(account_id)


async def balance_of(factory: Factory, account_id: int) -> int:
    async with factory() as session:
        value = (
            await session.execute(
                text("SELECT balance FROM accounts WHERE id = :id"), {"id": account_id}
            )
        ).scalar_one()
    return int(value)


async def count_rows(factory: Factory, table: str) -> int:
    async with factory() as session:
        value = (await session.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one()  # noqa: S608
    return int(value)


async def do_transfer(
    factory: Factory, client_id: int, from_id: int, to_id: int, amount: int
) -> None:
    async with factory() as session:
        await transfer(
            session,
            client_id=client_id,
            idempotency_key="k1",
            from_account_id=from_id,
            to_account_id=to_id,
            amount=amount,
        )


def test_account_locks_are_ordered_by_id() -> None:
    query = " ".join(transfers_module.ACCOUNT_LOCK_QUERY.upper().split())

    assert "ORDER BY ID FOR UPDATE" in query


async def test_transfer_moves_money_and_writes_entries(session_factory: Factory) -> None:
    client_id = await seed_client(session_factory)
    a = await seed_account(session_factory, client_id, balance=1000)
    b = await seed_account(session_factory, client_id)

    async with session_factory() as session:
        result = await transfer(
            session,
            client_id=client_id,
            idempotency_key="k1",
            from_account_id=a,
            to_account_id=b,
            amount=300,
        )

    assert (result.from_balance, result.to_balance) == (700, 300)
    assert await balance_of(session_factory, a) == 700
    assert await balance_of(session_factory, b) == 300

    async with session_factory() as session:
        rows = (
            await session.execute(
                text("SELECT account_id, amount, balance_after FROM entries ORDER BY amount")
            )
        ).all()
    assert [(r.account_id, r.amount, r.balance_after) for r in rows] == [
        (a, -300, 700),
        (b, 300, 300),
    ]


async def test_entries_of_transfer_sum_to_zero(session_factory: Factory) -> None:
    client_id = await seed_client(session_factory)
    a = await seed_account(session_factory, client_id, balance=500)
    b = await seed_account(session_factory, client_id)
    await do_transfer(session_factory, client_id, a, b, 200)

    async with session_factory() as session:
        total = (await session.execute(text("SELECT sum(amount) FROM entries"))).scalar_one()
    assert total == 0


async def test_insufficient_funds_changes_nothing(session_factory: Factory) -> None:
    client_id = await seed_client(session_factory)
    a = await seed_account(session_factory, client_id, balance=100)
    b = await seed_account(session_factory, client_id)

    with pytest.raises(InsufficientFunds):
        await do_transfer(session_factory, client_id, a, b, 101)

    assert await balance_of(session_factory, a) == 100
    assert await balance_of(session_factory, b) == 0
    assert await count_rows(session_factory, "transfers") == 0
    assert await count_rows(session_factory, "entries") == 0


async def test_unknown_account_rejected(session_factory: Factory) -> None:
    client_id = await seed_client(session_factory)
    a = await seed_account(session_factory, client_id, balance=100)
    with pytest.raises(AccountNotFound):
        await do_transfer(session_factory, client_id, a, 999_999, 10)


async def test_currency_mismatch_rejected(session_factory: Factory) -> None:
    client_id = await seed_client(session_factory)
    a = await seed_account(session_factory, client_id, currency="USD", balance=100)
    b = await seed_account(session_factory, client_id, currency="EUR")
    with pytest.raises(CurrencyMismatch):
        await do_transfer(session_factory, client_id, a, b, 10)


@pytest.mark.parametrize("amount", [0, -5])
async def test_non_positive_amount_rejected(session_factory: Factory, amount: int) -> None:
    client_id = await seed_client(session_factory)
    a = await seed_account(session_factory, client_id, balance=100)
    b = await seed_account(session_factory, client_id)
    with pytest.raises(InvalidAmount):
        await do_transfer(session_factory, client_id, a, b, amount)


async def test_transfer_to_same_account_rejected(session_factory: Factory) -> None:
    client_id = await seed_client(session_factory)
    a = await seed_account(session_factory, client_id, balance=100)
    with pytest.raises(SameAccountTransfer):
        await do_transfer(session_factory, client_id, a, a, 10)


async def test_system_account_may_go_negative(session_factory: Factory) -> None:
    client_id = await seed_client(session_factory)
    system = await seed_account(session_factory, None, allow_negative=True)
    user = await seed_account(session_factory, client_id)

    await do_transfer(session_factory, client_id, system, user, 500)

    assert await balance_of(session_factory, system) == -500
    assert await balance_of(session_factory, user) == 500


async def test_failure_mid_transfer_rolls_everything_back(
    session_factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    client_id = await seed_client(session_factory)
    a = await seed_account(session_factory, client_id, balance=1000)
    b = await seed_account(session_factory, client_id)

    async def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("simulated failure after balances were updated")

    monkeypatch.setattr(transfers_module, "_write_transfer", boom)

    with pytest.raises(RuntimeError):
        await do_transfer(session_factory, client_id, a, b, 300)

    assert await balance_of(session_factory, a) == 1000
    assert await balance_of(session_factory, b) == 0
    assert await count_rows(session_factory, "transfers") == 0


async def test_transfer_of_the_entire_balance_succeeds(session_factory: Factory) -> None:
    client_id = await seed_client(session_factory)
    a = await seed_account(session_factory, client_id, balance=100)
    b = await seed_account(session_factory, client_id)

    await do_transfer(session_factory, client_id, a, b, 100)

    assert await balance_of(session_factory, a) == 0
    assert await balance_of(session_factory, b) == 100
