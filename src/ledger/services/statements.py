"""Account statement: the entries of one account, newest first, with keyset pagination.

Pages are ordered by entry id (the order in which entries were written). The cursor is
the id of the last entry of the previous page, so a page costs the same at any depth
and new entries never shift pages that were already read.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ledger.domain.errors import InvalidFilter
from ledger.services.accounts import ensure_owned
from ledger.services.pagination import decode_cursor, encode_cursor

StatementKind = Literal["transfer", "reversal", "capture"]


@dataclass(frozen=True)
class StatementEntry:
    id: int
    transfer_id: int
    kind: str
    amount: int
    currency: str
    balance_after: int
    created_at: datetime


@dataclass(frozen=True)
class StatementPage:
    items: list[StatementEntry]
    next_cursor: str | None


def build_statement_query(
    *,
    account_id: int,
    fetch_limit: int,
    cursor_id: int | None,
    kind: str | None,
    created_from: datetime | None,
    created_to: datetime | None,
) -> tuple[str, dict[str, Any]]:
    """Build the statement query; only fixed fragments are added, values are bound."""
    sql = (
        "SELECT e.id, e.transfer_id, t.kind, e.amount, e.currency, "
        "e.balance_after, e.created_at "
        "FROM entries e JOIN transfers t ON t.id = e.transfer_id "
        "WHERE e.account_id = :account_id"
    )
    params: dict[str, Any] = {"account_id": account_id, "limit": fetch_limit}
    if cursor_id is not None:
        sql += " AND e.id < :cursor_id"
        params["cursor_id"] = cursor_id
    if kind is not None:
        sql += " AND t.kind = :kind"
        params["kind"] = kind
    if created_from is not None:
        sql += " AND e.created_at >= :created_from"
        params["created_from"] = created_from
    if created_to is not None:
        sql += " AND e.created_at < :created_to"
        params["created_to"] = created_to
    sql += " ORDER BY e.id DESC LIMIT :limit"
    return sql, params


async def get_statement(
    session: AsyncSession,
    client_id: int,
    account_id: int,
    *,
    limit: int = 50,
    cursor: str | None = None,
    kind: StatementKind | None = None,
    created_from: datetime | None = None,
    created_to: datetime | None = None,
) -> StatementPage:
    # Someone else's account looks like a missing one.
    await ensure_owned(session, client_id, [account_id])
    if created_from is not None and created_to is not None and created_from >= created_to:
        raise InvalidFilter("created_from must be earlier than created_to")
    cursor_id = None if cursor is None else decode_cursor(cursor)

    sql, params = build_statement_query(
        account_id=account_id,
        fetch_limit=limit + 1,  # one extra row tells whether another page exists
        cursor_id=cursor_id,
        kind=kind,
        created_from=created_from,
        created_to=created_to,
    )
    rows = (await session.execute(text(sql), params)).all()
    items = [
        StatementEntry(
            id=int(row.id),
            transfer_id=int(row.transfer_id),
            kind=str(row.kind),
            amount=int(row.amount),
            currency=str(row.currency),
            balance_after=int(row.balance_after),
            created_at=row.created_at,
        )
        for row in rows[:limit]
    ]
    next_cursor = encode_cursor(items[-1].id) if len(rows) > limit else None
    return StatementPage(items, next_cursor)
