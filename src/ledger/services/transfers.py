"""Atomic transfer between two accounts.

Both account rows are locked in ascending id order (this prevents deadlocks
between opposite transfers), business rules are checked, then the transfer,
balance updates and entries are written in one transaction.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ledger.domain.errors import (
    AccountNotFound,
    CurrencyMismatch,
    InsufficientFunds,
    InvalidAmount,
    SameAccountTransfer,
)


@dataclass(frozen=True)
class TransferResult:
    transfer_id: int
    from_balance: int
    to_balance: int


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


async def _execute_transfer(
    session: AsyncSession,
    *,
    client_id: int,
    idempotency_key: str,
    from_account_id: int,
    to_account_id: int,
    amount: int,
) -> TransferResult:
    # Lock both rows in ascending id order, whatever the transfer direction.
    rows = (
        await session.execute(
            text(
                "SELECT id, currency, balance, allow_negative FROM accounts "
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
    if not source.allow_negative and source.balance < amount:
        raise InsufficientFunds(f"account {from_account_id} has {source.balance}, needs {amount}")

    transfer_id = int(
        (
            await session.execute(
                text(
                    "INSERT INTO transfers (client_id, idempotency_key, kind) "
                    "VALUES (:client_id, :key, 'transfer') RETURNING id"
                ),
                {"client_id": client_id, "key": idempotency_key},
            )
        ).scalar_one()
    )

    # Balances are changed in SQL, never computed in Python.
    update_sql = text(
        "UPDATE accounts SET balance = balance + :delta WHERE id = :id RETURNING balance"
    )
    from_balance = int(
        (await session.execute(update_sql, {"delta": -amount, "id": from_account_id})).scalar_one()
    )
    to_balance = int(
        (await session.execute(update_sql, {"delta": amount, "id": to_account_id})).scalar_one()
    )

    await _insert_entries(
        session,
        transfer_id=transfer_id,
        from_account_id=from_account_id,
        to_account_id=to_account_id,
        currency=str(source.currency),
        amount=amount,
        from_balance=from_balance,
        to_balance=to_balance,
    )
    return TransferResult(transfer_id, from_balance, to_balance)


async def _insert_entries(
    session: AsyncSession,
    *,
    transfer_id: int,
    from_account_id: int,
    to_account_id: int,
    currency: str,
    amount: int,
    from_balance: int,
    to_balance: int,
) -> None:
    await session.execute(
        text(
            "INSERT INTO entries (transfer_id, account_id, amount, currency, balance_after) "
            "VALUES (:t, :from_id, :neg, :cur, :from_bal), (:t, :to_id, :pos, :cur, :to_bal)"
        ),
        {
            "t": transfer_id,
            "from_id": from_account_id,
            "neg": -amount,
            "cur": currency,
            "from_bal": from_balance,
            "to_id": to_account_id,
            "pos": amount,
            "to_bal": to_balance,
        },
    )
