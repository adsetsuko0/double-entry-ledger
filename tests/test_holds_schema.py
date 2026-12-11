from __future__ import annotations

import asyncpg
import pytest

from tests.helpers import Conn, make_account, make_client, make_transfer


async def make_hold_row(
    conn: Conn,
    client_id: int,
    source: int,
    destination: int,
    hold_transfer: int,
    *,
    amount: int = 100,
    status: str = "active",
    currency: str = "USD",
    settle_transfer: int | None = None,
) -> int:
    return int(
        await conn.fetchval(
            "INSERT INTO holds (client_id, source_account_id, destination_account_id, currency, "
            "amount, status, hold_transfer_id, settle_transfer_id, settled_at) "
            "VALUES ($1, $2, $3, $4, $5, $6, $7, $8::bigint, "
            "CASE WHEN $8::bigint IS NULL THEN NULL ELSE now() END) RETURNING id",
            client_id,
            source,
            destination,
            currency,
            amount,
            status,
            hold_transfer,
            settle_transfer,
        )
    )


async def setup(conn: Conn) -> tuple[int, int, int, int]:
    client = await make_client(conn)
    source = await make_account(conn, client, balance=1000)
    destination = await make_account(conn, client)
    hold_transfer = await make_transfer(conn, client, key="h1", kind="hold")
    return client, source, destination, hold_transfer


async def test_valid_active_hold_is_accepted(conn: Conn) -> None:
    client, source, destination, transfer = await setup(conn)
    await make_hold_row(conn, client, source, destination, transfer)


async def test_hold_amount_must_be_positive(conn: Conn) -> None:
    client, source, destination, transfer = await setup(conn)
    with pytest.raises(asyncpg.CheckViolationError):
        await make_hold_row(conn, client, source, destination, transfer, amount=0)


async def test_hold_status_must_be_known(conn: Conn) -> None:
    client, source, destination, transfer = await setup(conn)
    with pytest.raises(asyncpg.CheckViolationError):
        await make_hold_row(conn, client, source, destination, transfer, status="paused")


async def test_active_hold_cannot_have_a_settle_transfer(conn: Conn) -> None:
    client, source, destination, transfer = await setup(conn)
    settle = await make_transfer(conn, client, key="s1", kind="capture")
    with pytest.raises(asyncpg.CheckViolationError):
        await make_hold_row(conn, client, source, destination, transfer, settle_transfer=settle)


async def test_settled_hold_needs_a_settle_transfer(conn: Conn) -> None:
    client, source, destination, transfer = await setup(conn)
    with pytest.raises(asyncpg.CheckViolationError):
        await make_hold_row(conn, client, source, destination, transfer, status="captured")


async def test_hold_accounts_must_differ(conn: Conn) -> None:
    client, source, _, transfer = await setup(conn)
    with pytest.raises(asyncpg.CheckViolationError):
        await make_hold_row(conn, client, source, source, transfer)


async def test_hold_currency_must_match_both_accounts(conn: Conn) -> None:
    client, source, destination, transfer = await setup(conn)
    with pytest.raises(asyncpg.ForeignKeyViolationError):
        await make_hold_row(conn, client, source, destination, transfer, currency="EUR")


async def test_hold_transfer_is_unique(conn: Conn) -> None:
    client, source, destination, transfer = await setup(conn)
    await make_hold_row(conn, client, source, destination, transfer)
    with pytest.raises(asyncpg.UniqueViolationError):
        await make_hold_row(conn, client, source, destination, transfer)


async def test_held_cannot_be_negative(conn: Conn) -> None:
    _, source, _, _ = await setup(conn)
    with pytest.raises(asyncpg.CheckViolationError):
        await conn.execute("UPDATE accounts SET held = -1 WHERE id = $1", source)


async def test_regular_account_cannot_hold_more_than_its_balance(conn: Conn) -> None:
    _, source, _, _ = await setup(conn)
    with pytest.raises(asyncpg.CheckViolationError):
        await conn.execute("UPDATE accounts SET held = 1001 WHERE id = $1", source)


async def test_system_account_may_hold_without_funds(conn: Conn) -> None:
    system = await make_account(conn, None, allow_negative=True)
    await conn.execute("UPDATE accounts SET held = 5 WHERE id = $1", system)


async def test_hold_cannot_be_deleted(conn: Conn) -> None:
    client, source, destination, transfer = await setup(conn)
    hold = await make_hold_row(conn, client, source, destination, transfer)
    with pytest.raises(asyncpg.RestrictViolationError):
        await conn.execute("DELETE FROM holds WHERE id = $1", hold)


async def test_terms_of_a_hold_cannot_change(conn: Conn) -> None:
    client, source, destination, transfer = await setup(conn)
    hold = await make_hold_row(conn, client, source, destination, transfer)
    with pytest.raises(asyncpg.RestrictViolationError):
        await conn.execute("UPDATE holds SET amount = 5 WHERE id = $1", hold)


async def test_active_hold_can_be_settled_once(conn: Conn) -> None:
    client, source, destination, transfer = await setup(conn)
    hold = await make_hold_row(conn, client, source, destination, transfer)
    settle = await make_transfer(conn, client, key="s1", kind="capture")

    await conn.execute(
        "UPDATE holds SET status = 'captured', settle_transfer_id = $2, settled_at = now() "
        "WHERE id = $1",
        hold,
        settle,
    )
    with pytest.raises(asyncpg.RestrictViolationError):
        await conn.execute("UPDATE holds SET status = 'voided' WHERE id = $1", hold)
