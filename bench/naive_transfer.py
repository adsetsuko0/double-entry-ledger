"""Deliberately unsafe transfer, used only as the 'before' in benchmarks.

Reads balances, computes new balances in Python and writes them back without
any row lock. Never use outside benchmarks.
"""

import asyncpg
from asyncpg.pool import PoolConnectionProxy

from ledger.domain.errors import InsufficientFunds


async def naive_transfer(
    conn: asyncpg.Connection | PoolConnectionProxy,
    *,
    client_id: int,
    idempotency_key: str,
    from_account_id: int,
    to_account_id: int,
    amount: int,
) -> None:
    async with conn.transaction():
        source = await conn.fetchval("SELECT balance FROM accounts WHERE id = $1", from_account_id)
        target = await conn.fetchval("SELECT balance FROM accounts WHERE id = $1", to_account_id)
        if source < amount:
            raise InsufficientFunds(f"account {from_account_id} has {source}, needs {amount}")

        transfer_id = await conn.fetchval(
            "INSERT INTO transfers (client_id, idempotency_key, kind) "
            "VALUES ($1, $2, 'transfer') RETURNING id",
            client_id,
            idempotency_key,
        )
        new_source = source - amount
        new_target = target + amount
        await conn.execute(
            "UPDATE accounts SET balance = $1 WHERE id = $2", new_source, from_account_id
        )
        await conn.execute(
            "UPDATE accounts SET balance = $1 WHERE id = $2", new_target, to_account_id
        )
        await conn.execute(
            "INSERT INTO entries (transfer_id, account_id, amount, currency, balance_after) "
            "VALUES ($1, $2, $3, 'USD', $4), ($1, $5, $6, 'USD', $7)",
            transfer_id,
            from_account_id,
            -amount,
            new_source,
            to_account_id,
            amount,
            new_target,
        )
