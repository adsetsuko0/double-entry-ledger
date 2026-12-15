from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import bindparam, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ledger.db.models import Account
from ledger.domain.errors import AccountNotFound, InvalidCurrency
from ledger.services.pagination import decode_cursor, encode_cursor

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


@dataclass(frozen=True)
class AccountView:
    id: int
    currency: str
    balance: int
    held: int
    available: int
    created_at: datetime


OWNED_SQL = text("SELECT id FROM accounts WHERE id IN :ids AND client_id = :client_id").bindparams(
    bindparam("ids", expanding=True)
)


async def get_account_view(session: AsyncSession, client_id: int, account_id: int) -> AccountView:
    """Read an account of this client; someone else's account looks like a missing one."""
    row = (
        await session.execute(
            text(
                "SELECT id, currency, balance, held, created_at FROM accounts "
                "WHERE id = :id AND client_id = :client_id"
            ),
            {"id": account_id, "client_id": client_id},
        )
    ).first()
    if row is None:
        raise AccountNotFound(f"account {account_id} not found")
    balance, held = int(row.balance), int(row.held)
    return AccountView(
        id=int(row.id),
        currency=str(row.currency),
        balance=balance,
        held=held,
        available=balance - held,
        created_at=row.created_at,
    )


async def ensure_owned(session: AsyncSession, client_id: int, account_ids: Sequence[int]) -> None:
    """Require that every account belongs to the client (system accounts never do)."""
    wanted = sorted(set(account_ids))
    result = await session.execute(OWNED_SQL, {"ids": wanted, "client_id": client_id})
    owned = {int(account_id) for account_id in result.scalars()}
    for account_id in wanted:
        if account_id not in owned:
            raise AccountNotFound(f"account {account_id} not found")


@dataclass(frozen=True)
class AccountPage:
    items: list[AccountView]
    next_cursor: str | None


LIST_SQL = text(
    "SELECT id, currency, balance, held, created_at FROM accounts "
    "WHERE client_id = :client_id AND id > :cursor_id ORDER BY id LIMIT :limit"
)


async def list_accounts(
    session: AsyncSession, client_id: int, *, limit: int = 50, cursor: str | None = None
) -> AccountPage:
    """The accounts of one client by ascending id; the cursor is the last id of the page."""
    cursor_id = 0 if cursor is None else decode_cursor(cursor)
    rows = (
        await session.execute(
            LIST_SQL, {"client_id": client_id, "cursor_id": cursor_id, "limit": limit + 1}
        )
    ).all()
    items = [
        AccountView(
            id=int(row.id),
            currency=str(row.currency),
            balance=int(row.balance),
            held=int(row.held),
            available=int(row.balance) - int(row.held),
            created_at=row.created_at,
        )
        for row in rows[:limit]
    ]
    next_cursor = encode_cursor(items[-1].id) if len(rows) > limit else None
    return AccountPage(items, next_cursor)
