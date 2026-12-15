"""Read-side queries that are scoped to one client."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ledger.domain.errors import HoldNotFound, TransferNotFound


@dataclass(frozen=True)
class EntryView:
    account_id: int
    amount: int
    currency: str
    balance_after: int


@dataclass(frozen=True)
class TransferView:
    id: int
    kind: str
    reverses_transfer_id: int | None
    created_at: datetime
    entries: list[EntryView]


async def get_transfer_view(
    session: AsyncSession, client_id: int, transfer_id: int
) -> TransferView:
    """Read a transfer of this client; someone else's transfer looks like a missing one."""
    row = (
        await session.execute(
            text(
                "SELECT id, kind, reverses_transfer_id, created_at FROM transfers "
                "WHERE id = :id AND client_id = :client_id"
            ),
            {"id": transfer_id, "client_id": client_id},
        )
    ).first()
    if row is None:
        raise TransferNotFound(f"transfer {transfer_id} not found")

    entries = (
        await session.execute(
            text(
                "SELECT account_id, amount, currency, balance_after FROM entries "
                "WHERE transfer_id = :id ORDER BY id"
            ),
            {"id": transfer_id},
        )
    ).all()
    return TransferView(
        id=int(row.id),
        kind=str(row.kind),
        reverses_transfer_id=None
        if row.reverses_transfer_id is None
        else int(row.reverses_transfer_id),
        created_at=row.created_at,
        entries=[
            EntryView(int(e.account_id), int(e.amount), str(e.currency), int(e.balance_after))
            for e in entries
        ],
    )


@dataclass(frozen=True)
class HoldView:
    id: int
    source_account_id: int
    destination_account_id: int
    currency: str
    amount: int
    status: str
    hold_transfer_id: int
    settle_transfer_id: int | None
    created_at: datetime
    settled_at: datetime | None


async def get_hold_view(session: AsyncSession, client_id: int, hold_id: int) -> HoldView:
    """Read a hold of this client; someone else's hold looks like a missing one."""
    row = (
        await session.execute(
            text(
                "SELECT id, source_account_id, destination_account_id, currency, amount, "
                "status, hold_transfer_id, settle_transfer_id, created_at, settled_at "
                "FROM holds WHERE client_id = :client_id AND id = :id"
            ),
            {"client_id": client_id, "id": hold_id},
        )
    ).first()
    if row is None:
        raise HoldNotFound(f"hold {hold_id} not found")
    return HoldView(
        id=int(row.id),
        source_account_id=int(row.source_account_id),
        destination_account_id=int(row.destination_account_id),
        currency=str(row.currency),
        amount=int(row.amount),
        status=str(row.status),
        hold_transfer_id=int(row.hold_transfer_id),
        settle_transfer_id=None if row.settle_transfer_id is None else int(row.settle_transfer_id),
        created_at=row.created_at,
        settled_at=row.settled_at,
    )
