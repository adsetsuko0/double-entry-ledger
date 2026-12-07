from __future__ import annotations

import asyncpg

Conn = asyncpg.Connection


async def make_client(conn: Conn) -> int:
    return int(
        await conn.fetchval(
            "INSERT INTO api_clients (name, api_key_hash) VALUES ('c', 'h') RETURNING id"
        )
    )


async def make_account(conn: Conn, client_id: int | None, **cols: object) -> int:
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
    conn: Conn,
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


async def make_entry(
    conn: Conn, transfer_id: int, account_id: int, amount: int, currency: str = "USD"
) -> int:
    return int(
        await conn.fetchval(
            "INSERT INTO entries (transfer_id, account_id, amount, currency, balance_after) "
            "VALUES ($1, $2, $3, $4, 0) RETURNING id",
            transfer_id,
            account_id,
            amount,
            currency,
        )
    )


async def make_balanced_pair(conn: Conn) -> tuple[int, int, int]:
    """Create a client, two accounts, one transfer and two balancing entries."""
    client_id = await make_client(conn)
    a = await make_account(conn, client_id, balance=100)
    b = await make_account(conn, client_id)
    transfer_id = await make_transfer(conn, client_id)
    await make_entry(conn, transfer_id, a, -100)
    await make_entry(conn, transfer_id, b, 100)
    return transfer_id, a, b
