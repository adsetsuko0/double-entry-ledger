"""Credit a client account from a system account (demos and manual operations).

This is a development tool, not a public operation: real deposits would need their
own flow. The money comes from a system account of the same currency, which is
created on first use and may go negative.
"""

from __future__ import annotations

import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ledger.domain.errors import AccountNotFound
from ledger.services.accounts import create_account
from ledger.services.transfers import TransferResult, transfer


async def fund_account(session: AsyncSession, *, account_id: int, amount: int) -> TransferResult:
    row = (
        await session.execute(
            text("SELECT client_id, currency FROM accounts WHERE id = :id"), {"id": account_id}
        )
    ).first()
    if row is None or row.client_id is None:
        raise AccountNotFound(f"account {account_id} not found")

    system_id = (
        await session.execute(
            text(
                "SELECT id FROM accounts WHERE client_id IS NULL AND currency = :currency "
                "ORDER BY id LIMIT 1"
            ),
            {"currency": row.currency},
        )
    ).scalar_one_or_none()
    if system_id is None:
        created = await create_account(
            session, client_id=None, currency=str(row.currency), allow_negative=True
        )
        system_id = created.id

    return await transfer(
        session,
        client_id=int(row.client_id),
        idempotency_key=f"fund-{uuid.uuid4().hex}",
        from_account_id=int(system_id),
        to_account_id=account_id,
        amount=amount,
    )
