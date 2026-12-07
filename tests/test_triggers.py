from __future__ import annotations

import asyncpg
import pytest

from tests.helpers import (
    Conn,
    make_account,
    make_balanced_pair,
    make_client,
    make_entry,
    make_transfer,
)

CHECK_NOW = "SET CONSTRAINTS entries_zero_sum IMMEDIATE"


async def test_balanced_transfer_passes(conn: Conn) -> None:
    await make_balanced_pair(conn)
    await conn.execute(CHECK_NOW)


async def test_unbalanced_transfer_rejected(conn: Conn) -> None:
    client_id = await make_client(conn)
    account_id = await make_account(conn, client_id)
    transfer_id = await make_transfer(conn, client_id)
    await make_entry(conn, transfer_id, account_id, 100)
    with pytest.raises(asyncpg.CheckViolationError):
        await conn.execute(CHECK_NOW)


async def test_sum_is_checked_per_currency(conn: Conn) -> None:
    client_id = await make_client(conn)
    account_usd = await make_account(conn, client_id, currency="USD")
    account_eur = await make_account(conn, client_id, currency="EUR")
    transfer_id = await make_transfer(conn, client_id)

    await make_entry(conn, transfer_id, account_usd, -100, currency="USD")
    await make_entry(conn, transfer_id, account_eur, 100, currency="EUR")

    with pytest.raises(asyncpg.CheckViolationError):
        await conn.execute("SET CONSTRAINTS entries_zero_sum IMMEDIATE")


async def test_entry_cannot_be_updated(conn: Conn) -> None:
    transfer_id, _, _ = await make_balanced_pair(conn)
    with pytest.raises(asyncpg.RestrictViolationError):
        await conn.execute("UPDATE entries SET amount = 1 WHERE transfer_id = $1", transfer_id)


async def test_entry_cannot_be_deleted(conn: Conn) -> None:
    transfer_id, _, _ = await make_balanced_pair(conn)
    with pytest.raises(asyncpg.RestrictViolationError):
        await conn.execute("DELETE FROM entries WHERE transfer_id = $1", transfer_id)


async def test_entries_cannot_be_truncated(conn: Conn) -> None:
    await make_balanced_pair(conn)
    await conn.execute("SET CONSTRAINTS entries_zero_sum IMMEDIATE")

    with pytest.raises(asyncpg.RestrictViolationError):
        await conn.execute("TRUNCATE entries")
