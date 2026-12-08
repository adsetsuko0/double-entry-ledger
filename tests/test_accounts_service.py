from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ledger.domain.errors import AccountNotFound, InvalidCurrency
from ledger.services.accounts import create_account, get_balance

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


async def test_create_account_defaults(session_factory: Factory) -> None:
    client_id = await seed_client(session_factory)
    async with session_factory() as session:
        account = await create_account(session, client_id=client_id, currency="USD")

    assert account.id > 0
    assert account.currency == "USD"
    assert account.balance == 0
    assert account.allow_negative is False


async def test_new_account_has_zero_balance(session_factory: Factory) -> None:
    client_id = await seed_client(session_factory)
    async with session_factory() as session:
        account = await create_account(session, client_id=client_id, currency="EUR")
        assert await get_balance(session, account.id) == 0


async def test_get_balance_of_unknown_account(session_factory: Factory) -> None:
    async with session_factory() as session:
        with pytest.raises(AccountNotFound):
            await get_balance(session, 999_999)


@pytest.mark.parametrize("currency", ["usd", "US", "USDX", "12A", ""])
async def test_invalid_currency_rejected(session_factory: Factory, currency: str) -> None:
    client_id = await seed_client(session_factory)
    async with session_factory() as session:
        with pytest.raises(InvalidCurrency):
            await create_account(session, client_id=client_id, currency=currency)


async def test_system_account_without_client(session_factory: Factory) -> None:
    async with session_factory() as session:
        account = await create_account(session, client_id=None, currency="USD", allow_negative=True)
    assert account.client_id is None
    assert account.allow_negative is True


async def test_database_rejects_system_account_that_cannot_go_negative(
    session_factory: Factory,
) -> None:
    async with session_factory() as session:
        with pytest.raises(IntegrityError):
            await create_account(session, client_id=None, currency="USD", allow_negative=False)
