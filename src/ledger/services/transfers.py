"""Atomic transfer between two accounts, with idempotency keys.

Order inside one transaction:
1. claim the idempotency key (a duplicate waits here, holding no account locks);
2. lock both account rows in ascending id order (prevents deadlocks);
3. check business rules, write the transfer, balances and entries;
4. store the response next to the key and commit.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ledger.domain.errors import (
    AccountNotFound,
    CurrencyMismatch,
    IdempotencyKeyReused,
    InsufficientFunds,
    InvalidAmount,
    SameAccountTransfer,
)
from ledger.metrics import lock_timer
from ledger.services.audit import record_audit

UPDATE_BALANCES_SQL = text(
    "UPDATE accounts SET balance = balance + "
    "CASE WHEN id = CAST(:from_id AS BIGINT) THEN -CAST(:amount AS BIGINT) "
    "ELSE CAST(:amount AS BIGINT) END "
    "WHERE id IN (:from_id, :to_id) RETURNING id, balance"
)


@dataclass(frozen=True)
class TransferResult:
    transfer_id: int
    from_balance: int
    to_balance: int
    replayed: bool = False


def request_hash(from_account_id: int, to_account_id: int, amount: int) -> str:
    """Fingerprint of the request body (the key itself and the client are not part of it)."""
    canonical = json.dumps(
        {"from": from_account_id, "to": to_account_id, "amount": amount},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


async def transfer(
    session: AsyncSession,
    *,
    client_id: int,
    idempotency_key: str,
    from_account_id: int,
    to_account_id: int,
    amount: int,
) -> TransferResult:
    if amount <= 0:
        raise InvalidAmount(f"amount must be positive, got {amount}")
    if from_account_id == to_account_id:
        raise SameAccountTransfer("source and destination accounts must differ")

    try:
        result = await _execute_transfer(
            session,
            client_id=client_id,
            idempotency_key=idempotency_key,
            from_account_id=from_account_id,
            to_account_id=to_account_id,
            amount=amount,
        )
        # Deferred triggers (zero-sum check) fire here, at COMMIT.
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    return result


async def claim_idempotency_key(
    session: AsyncSession, client_id: int, key: str, digest: str
) -> TransferResult | None:
    """Return None if this request owns the key, or the stored result of the first one.

    ON CONFLICT DO NOTHING waits for a concurrent transaction that holds the same
    key, so after it returns the other transaction has either committed (we replay
    its stored response) or rolled back (we own the key).
    """
    claimed = (
        await session.execute(
            text(
                "INSERT INTO idempotency_keys (client_id, key, request_hash) "
                "VALUES (:client_id, :key, :hash) "
                "ON CONFLICT (client_id, key) DO NOTHING RETURNING key"
            ),
            {"client_id": client_id, "key": key, "hash": digest},
        )
    ).first()
    if claimed is not None:
        return None

    row = (
        await session.execute(
            text(
                "SELECT request_hash, response::text FROM idempotency_keys "
                "WHERE client_id = :client_id AND key = :key"
            ),
            {"client_id": client_id, "key": key},
        )
    ).one()
    if row[0] != digest:
        raise IdempotencyKeyReused(
            f"idempotency key {key!r} was already used with a different request"
        )
    if row[1] is None:
        raise RuntimeError(f"idempotency key {key!r} has no stored response")
    stored: dict[str, int] = json.loads(row[1])
    return TransferResult(
        transfer_id=stored["transfer_id"],
        from_balance=stored["from_balance"],
        to_balance=stored["to_balance"],
        replayed=True,
    )


async def store_response(
    session: AsyncSession, client_id: int, key: str, result: TransferResult
) -> None:
    payload = json.dumps(
        {
            "transfer_id": result.transfer_id,
            "from_balance": result.from_balance,
            "to_balance": result.to_balance,
        }
    )
    await session.execute(
        text(
            "UPDATE idempotency_keys SET response = CAST(:response AS jsonb) "
            "WHERE client_id = :client_id AND key = :key"
        ),
        {"response": payload, "client_id": client_id, "key": key},
    )


ACCOUNT_LOCK_QUERY = (
    "SELECT id, currency, balance, held, allow_negative FROM accounts "
    "WHERE id IN (:a, :b) ORDER BY id FOR UPDATE"
)


async def _execute_transfer(
    session: AsyncSession,
    *,
    client_id: int,
    idempotency_key: str,
    from_account_id: int,
    to_account_id: int,
    amount: int,
) -> TransferResult:
    digest = request_hash(from_account_id, to_account_id, amount)
    replay = await claim_idempotency_key(session, client_id, idempotency_key, digest)
    if replay is not None:
        return replay

    # Lock both rows in ascending id order, whatever the transfer direction.
    with lock_timer("transfer"):
        rows = (
            await session.execute(
                text(
                    "SELECT id, currency, balance, held, allow_negative FROM accounts "
                    "WHERE id IN (:a, :b) ORDER BY id FOR UPDATE"
                ),
                {"a": from_account_id, "b": to_account_id},
            )
        ).all()
    accounts = {int(row.id): row for row in rows}

    for account_id in (from_account_id, to_account_id):
        if account_id not in accounts:
            raise AccountNotFound(f"account {account_id} not found")

    source = accounts[from_account_id]
    target = accounts[to_account_id]

    if source.currency != target.currency:
        raise CurrencyMismatch(f"cannot transfer {source.currency} to {target.currency}")
    available = source.balance - source.held
    if not source.allow_negative and available < amount:
        raise InsufficientFunds(
            f"account {from_account_id} has {available} available "
            f"({source.balance} minus {source.held} held), needs {amount}"
        )

    # Balances are changed in SQL, never computed in Python. One statement updates both rows
    # (they are already locked, in ascending id order).
    balances = {
        int(row.id): int(row.balance)
        for row in (
            await session.execute(
                UPDATE_BALANCES_SQL,
                {"from_id": from_account_id, "to_id": to_account_id, "amount": amount},
            )
        ).all()
    }
    from_balance = balances[from_account_id]
    to_balance = balances[to_account_id]

    transfer_id = await _write_transfer(
        session,
        client_id=client_id,
        idempotency_key=idempotency_key,
        from_account_id=from_account_id,
        to_account_id=to_account_id,
        currency=str(source.currency),
        amount=amount,
        from_balance=from_balance,
        to_balance=to_balance,
    )

    result = TransferResult(transfer_id, from_balance, to_balance)
    await store_response(session, client_id, idempotency_key, result)
    await record_audit(
        session,
        client_id=client_id,
        action="transfer",
        transfer_id=transfer_id,
        idempotency_key=idempotency_key,
        details={
            "from_account_id": from_account_id,
            "to_account_id": to_account_id,
            "amount": amount,
        },
    )
    return result


async def _write_transfer(
    session: AsyncSession,
    *,
    client_id: int,
    idempotency_key: str,
    from_account_id: int,
    to_account_id: int,
    currency: str,
    amount: int,
    from_balance: int,
    to_balance: int,
) -> int:
    """Insert the transfer row and both entries in one statement; return the transfer id."""
    row = (
        await session.execute(
            text(
                "WITH new_transfer AS ("
                "INSERT INTO transfers (client_id, idempotency_key, kind) "
                "VALUES (:client_id, :key, 'transfer') RETURNING id) "
                "INSERT INTO entries (transfer_id, account_id, amount, currency, balance_after) "
                "SELECT new_transfer.id, v.account_id, v.amount, CAST(:cur AS CHAR(3)), "
                "v.balance_after FROM new_transfer CROSS JOIN ("
                "VALUES (CAST(:from_id AS BIGINT), "
                "CAST(:neg AS BIGINT), CAST(:from_bal AS BIGINT)), "
                "(CAST(:to_id AS BIGINT), CAST(:pos AS BIGINT), CAST(:to_bal AS BIGINT))"
                ") AS v(account_id, amount, balance_after) "
                "RETURNING transfer_id"
            ),
            {
                "client_id": client_id,
                "key": idempotency_key,
                "cur": currency,
                "from_id": from_account_id,
                "neg": -amount,
                "from_bal": from_balance,
                "to_id": to_account_id,
                "pos": amount,
                "to_bal": to_balance,
            },
        )
    ).first()
    if row is None:
        raise RuntimeError("Transfer and entries were not inserted")

    return int(row.transfer_id)
