from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ledger.db.models import Account
from ledger.domain.errors import AccountNotFound, InvalidCurrency

CURRENCY_PATTERN = re.compile(r"[A-Z]{3}")


async def create_account(
    session: AsyncSession,
    *,
    client_id: int | None,
    currency: str,
    allow_negative: bool = False,
) -> Account:
    if not CURRENCY_PATTERN.fullmatch(currency):
        raise InvalidCurrency(f"currency must be 3 uppercase letters, got {currency!r}")

    account = Account(client_id=client_id, currency=currency, allow_negative=allow_negative)
    session.add(account)
    try:
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    return account


async def get_balance(session: AsyncSession, account_id: int) -> int:
    balance = (
        await session.execute(select(Account.balance).where(Account.id == account_id))
    ).scalar_one_or_none()
    if balance is None:
        raise AccountNotFound(f"account {account_id} not found")
    return int(balance)
