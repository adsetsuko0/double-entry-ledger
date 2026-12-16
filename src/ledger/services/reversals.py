"""Reversal (storno): undo a transfer by posting mirrored entries.

History is never edited. A new transfer of kind 'reversal' references the original
and carries entries with the opposite sign. Order inside one transaction:
1. claim the idempotency key (a duplicate waits here and holds no other locks);
2. lock the original transfer row (serializes reversals of the same transfer);
3. lock the affected accounts in ascending id order;
4. check funds, write the reversal, update balances, write the mirrored entries;
5. store the response next to the key and commit.
"""

from __future__ import annotations

import hashlib
import json

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from ledger.domain.errors import (
    AlreadyReversed,
    InsufficientFunds,
    TransferNotFound,
    TransferNotReversible,
)
from ledger.metrics import lock_timer
from ledger.services.audit import record_audit
from ledger.services.transfers import TransferResult, claim_idempotency_key, store_response

LOCK_ACCOUNTS_SQL = text(
    "SELECT id, balance, held, allow_negative FROM accounts WHERE id IN :ids ORDER BY id FOR UPDATE"
).bindparams(bindparam("ids", expanding=True))

UPDATE_BALANCE_SQL = text(
    "UPDATE accounts SET balance = balance + :delta WHERE id = :id RETURNING balance"
)


def reversal_hash(transfer_id: int) -> str:
    """Fingerprint of a reversal request; it differs from the hash of any transfer."""
    canonical = json.dumps(
        {"op": "reverse", "transfer_id": transfer_id},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


async def reverse_transfer(
    session: AsyncSession,
    *,
    client_id: int,
    idempotency_key: str,
    transfer_id: int,
) -> TransferResult:
    """Reverse a transfer.

    The returned from_balance is the balance after the reversal of the account that
    the reversal debits, to_balance that of the account it credits.
    """
    try:
        result = await _execute_reversal(
            session,
            client_id=client_id,
            idempotency_key=idempotency_key,
            transfer_id=transfer_id,
        )
        # Deferred triggers (zero-sum check) fire here, at COMMIT.
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    return result


async def _execute_reversal(
    session: AsyncSession,
    *,
    client_id: int,
    idempotency_key: str,
    transfer_id: int,
) -> TransferResult:
    replay = await claim_idempotency_key(
        session, client_id, idempotency_key, reversal_hash(transfer_id)
    )
    if replay is not None:
        return replay

    original = (
        await session.execute(
            text("SELECT id, client_id, kind FROM transfers WHERE id = :id FOR UPDATE"),
            {"id": transfer_id},
        )
    ).first()
    # A transfer of another client looks like a missing one.
    if original is None or int(original.client_id) != client_id:
        raise TransferNotFound(f"transfer {transfer_id} not found")
    if original.kind != "transfer":
        raise TransferNotReversible(f"a transfer of kind {original.kind!r} cannot be reversed")

    existing = (
        await session.execute(
            text("SELECT id FROM transfers WHERE reverses_transfer_id = :id"),
            {"id": transfer_id},
        )
    ).first()
    if existing is not None:
        raise AlreadyReversed(
            f"transfer {transfer_id} was already reversed by transfer {existing.id}"
        )

    entries = (
        await session.execute(
            text(
                "SELECT account_id, amount, currency FROM entries "
                "WHERE transfer_id = :id ORDER BY id"
            ),
            {"id": transfer_id},
        )
    ).all()
    if not entries:
        raise TransferNotReversible(f"transfer {transfer_id} has no entries")

    delta: dict[int, int] = {}
    for entry in entries:
        account_id = int(entry.account_id)
        delta[account_id] = delta.get(account_id, 0) - int(entry.amount)
    account_ids = sorted(delta)

    # Lock every affected account in ascending id order, like a normal transfer.
    with lock_timer("reversal"):
        locked = (await session.execute(LOCK_ACCOUNTS_SQL, {"ids": account_ids})).all()

    accounts = {int(row.id): row for row in locked}

    for account_id, delta_amount in delta.items():
        account = accounts[account_id]
        available = int(account.balance) - int(account.held)

        if not account.allow_negative and available + delta_amount < 0:
            raise InsufficientFunds(
                f"account {account_id} has {available} available, "
                f"the reversal needs {-delta_amount}"
            )

    reversal_id = int(
        (
            await session.execute(
                text(
                    "INSERT INTO transfers "
                    "(client_id, idempotency_key, kind, reverses_transfer_id) "
                    "VALUES (:client_id, :key, 'reversal', :original) RETURNING id"
                ),
                {"client_id": client_id, "key": idempotency_key, "original": transfer_id},
            )
        ).scalar_one()
    )

    debit_balance: int | None = None
    credit_balance: int | None = None
    for entry in entries:
        amount = -int(entry.amount)
        balance_after = int(
            (
                await session.execute(
                    UPDATE_BALANCE_SQL, {"delta": amount, "id": int(entry.account_id)}
                )
            ).scalar_one()
        )
        await session.execute(
            text(
                "INSERT INTO entries (transfer_id, account_id, amount, currency, balance_after) "
                "VALUES (:t, :account, :amount, :currency, :balance_after)"
            ),
            {
                "t": reversal_id,
                "account": int(entry.account_id),
                "amount": amount,
                "currency": str(entry.currency),
                "balance_after": balance_after,
            },
        )
        if amount < 0 and debit_balance is None:
            debit_balance = balance_after
        if amount > 0 and credit_balance is None:
            credit_balance = balance_after

    # The zero-sum trigger guarantees that both a debit and a credit entry exist.
    result = TransferResult(reversal_id, debit_balance or 0, credit_balance or 0)
    await store_response(session, client_id, idempotency_key, result)
    await record_audit(
        session,
        client_id=client_id,
        action="reversal",
        transfer_id=reversal_id,
        idempotency_key=idempotency_key,
        details={"reverses_transfer_id": transfer_id},
    )
    return result
