from __future__ import annotations

import asyncpg
import pytest


async def make_client(conn: asyncpg.Connection[asyncpg.Record]) -> int:
    return int(
        await conn.fetchval(
            "INSERT INTO api_clients (name, api_key_hash) VALUES ('c', 'h') RETURNING id"
        )
    )


async def make_account(
    conn: asyncpg.Connection[asyncpg.Record], client_id: int | None, **cols: object
) -> int:
    balance = cols.get("balance", 0)
    allow_negative = cols.get("allow_negative", False)
    currency = cols.get("currency", "USD")
    return int(
        await conn.fetchval(
            "INSERT INTO accounts (client_id, currency, balance, allow_negative) "
            "VALUES ($1, $2, $3, $4) RETURNING id",
            client_id,
            currency,
            balance,
            allow_negative,
        )
    )


async def make_transfer(
    conn: asyncpg.Connection[asyncpg.Record],
    client_id: int,
    key: str = "k1",
    kind: str = "transfer",
    reverses: int | None = None,
) -> int:
    return int(
        await conn.fetchval(
            "INSERT INTO transfers (client_id, idempotency_key, kind, reverses_transfer_id) "
            "VALUES ($1, $2, $3, $4) RETURNING id",
            client_id,
            key,
            kind,
            reverses,
        )
    )


async def test_regular_account_cannot_go_negative(
    conn: asyncpg.Connection[asyncpg.Record],
) -> None:
    client_id = await make_client(conn)
    with pytest.raises(asyncpg.CheckViolationError):
        await make_account(conn, client_id, balance=-1)


async def test_system_account_may_go_negative(
    conn: asyncpg.Connection[asyncpg.Record],
) -> None:
    await make_account(conn, None, balance=-500, allow_negative=True)


async def test_system_account_must_allow_negative(
    conn: asyncpg.Connection[asyncpg.Record],
) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        await make_account(conn, None, allow_negative=False)


async def test_currency_must_be_three_uppercase_letters(
    conn: asyncpg.Connection[asyncpg.Record],
) -> None:
    client_id = await make_client(conn)
    with pytest.raises(asyncpg.CheckViolationError):
        await make_account(conn, client_id, currency="usd")


async def test_entry_amount_cannot_be_zero(
    conn: asyncpg.Connection[asyncpg.Record],
) -> None:
    client_id = await make_client(conn)
    account_id = await make_account(conn, client_id)
    transfer_id = await make_transfer(conn, client_id)
    with pytest.raises(asyncpg.CheckViolationError):
        await conn.execute(
            "INSERT INTO entries (transfer_id, account_id, amount, currency, balance_after) "
            "VALUES ($1, $2, 0, 'USD', 0)",
            transfer_id,
            account_id,
        )


async def test_idempotency_key_unique_per_client(
    conn: asyncpg.Connection[asyncpg.Record],
) -> None:
    client_id = await make_client(conn)
    await make_transfer(conn, client_id, key="same")
    with pytest.raises(asyncpg.UniqueViolationError):
        await make_transfer(conn, client_id, key="same")


async def test_only_one_reversal_per_transfer(
    conn: asyncpg.Connection[asyncpg.Record],
) -> None:
    client_id = await make_client(conn)
    original = await make_transfer(conn, client_id, key="orig")
    await make_transfer(conn, client_id, key="r1", kind="reversal", reverses=original)
    with pytest.raises(asyncpg.UniqueViolationError):
        await make_transfer(conn, client_id, key="r2", kind="reversal", reverses=original)


async def test_reversal_requires_reference(
    conn: asyncpg.Connection[asyncpg.Record],
) -> None:
    client_id = await make_client(conn)
    with pytest.raises(asyncpg.CheckViolationError):
        await make_transfer(conn, client_id, kind="reversal", reverses=None)


async def test_unknown_transfer_kind_rejected(
    conn: asyncpg.Connection[asyncpg.Record],
) -> None:
    client_id = await make_client(conn)
    with pytest.raises(asyncpg.CheckViolationError):
        await make_transfer(conn, client_id, kind="gift")
