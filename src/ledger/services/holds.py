"""Holds: reserve money first, move it later (like a card authorization).

A hold reserves an amount on the source account without moving it: `accounts.held`
grows, so the available balance (balance - held) shrinks. Later the hold is either
captured (the money moves to the destination, the reservation disappears) or voided
(the reservation disappears). A hold is settled exactly once.

Lock order inside one transaction, the same global order as everywhere else:
idempotency key, then the hold row, then account rows in ascending id order.
Creating a hold locks BOTH accounts: the composite foreign keys of `holds` take
key-share locks on both rows, so locking only the source could make opposite holds
(a->b and b->a) wait for each other.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Row, bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from ledger.domain.errors import (
    AccountNotFound,
    CurrencyMismatch,
    HoldNotActive,
    HoldNotFound,
    InsufficientFunds,
    InvalidAmount,
    SameAccountTransfer,
)
from ledger.metrics import lock_timer
from ledger.services.audit import record_audit
from ledger.services.idempotency import claim_key, store_payload

LOCK_ACCOUNTS_SQL = text(
    "SELECT id, currency, balance, held, allow_negative FROM accounts "
    "WHERE id IN :ids ORDER BY id FOR UPDATE"
).bindparams(bindparam("ids", expanding=True))


@dataclass(frozen=True)
class HoldResult:
    hold_id: int
    transfer_id: int  # the transfer row of this operation (hold, capture or void)
    status: str  # "active", "captured" or "voided"
    replayed: bool = False


def request_digest(**fields: object) -> str:
    """Fingerprint of a request; the `op` field keeps it distinct from other operations."""
    canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


async def _insert_transfer(session: AsyncSession, client_id: int, key: str, kind: str) -> int:
    value = (
        await session.execute(
            text(
                "INSERT INTO transfers (client_id, idempotency_key, kind) "
                "VALUES (:client_id, :key, :kind) RETURNING id"
            ),
            {"client_id": client_id, "key": key, "kind": kind},
        )
    ).scalar_one()
    return int(value)


async def _load_active_hold(session: AsyncSession, client_id: int, hold_id: int) -> Row[Any]:
    hold = (
        await session.execute(
            text(
                "SELECT id, client_id, source_account_id, destination_account_id, "
                "currency, amount, status FROM holds WHERE id = :id FOR UPDATE"
            ),
            {"id": hold_id},
        )
    ).first()
    # A hold of another client looks like a missing one.
    if hold is None or int(hold.client_id) != client_id:
        raise HoldNotFound(f"hold {hold_id} not found")
    if hold.status != "active":
        raise HoldNotActive(f"hold {hold_id} is already {hold.status}")
    return hold


async def _settle_hold(session: AsyncSession, hold_id: int, status: str, transfer_id: int) -> None:
    await session.execute(
        text(
            "UPDATE holds SET status = :status, settle_transfer_id = :t, settled_at = now() "
            "WHERE id = :id"
        ),
        {"status": status, "t": transfer_id, "id": hold_id},
    )


# ------------------------------------------------------------------------ create


async def create_hold(
    session: AsyncSession,
    *,
    client_id: int,
    idempotency_key: str,
    source_account_id: int,
    destination_account_id: int,
    amount: int,
) -> HoldResult:
    if amount <= 0:
        raise InvalidAmount(f"amount must be positive, got {amount}")
    if source_account_id == destination_account_id:
        raise SameAccountTransfer("source and destination accounts must differ")
    try:
        result = await _create_hold(
            session,
            client_id=client_id,
            idempotency_key=idempotency_key,
            source_account_id=source_account_id,
            destination_account_id=destination_account_id,
            amount=amount,
        )
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    return result


async def _create_hold(
    session: AsyncSession,
    *,
    client_id: int,
    idempotency_key: str,
    source_account_id: int,
    destination_account_id: int,
    amount: int,
) -> HoldResult:
    digest = request_digest(
        op="hold", source=source_account_id, destination=destination_account_id, amount=amount
    )
    replay = await claim_key(session, client_id, idempotency_key, digest)
    if replay is not None:
        return HoldResult(replay["hold_id"], replay["transfer_id"], "active", replayed=True)

    with lock_timer("hold"):
        rows = (
            await session.execute(
                LOCK_ACCOUNTS_SQL, {"ids": sorted([source_account_id, destination_account_id])}
            )
        ).all()
    accounts = {int(row.id): row for row in rows}
    for account_id in (source_account_id, destination_account_id):
        if account_id not in accounts:
            raise AccountNotFound(f"account {account_id} not found")
    source = accounts[source_account_id]
    destination = accounts[destination_account_id]

    if source.currency != destination.currency:
        raise CurrencyMismatch(
            f"cannot hold {source.currency} for a {destination.currency} account"
        )
    available = source.balance - source.held
    if not source.allow_negative and available < amount:
        raise InsufficientFunds(
            f"account {source_account_id} has {available} available "
            f"({source.balance} minus {source.held} held), needs {amount}"
        )

    transfer_id = await _insert_transfer(session, client_id, idempotency_key, "hold")
    hold_id = int(
        (
            await session.execute(
                text(
                    "INSERT INTO holds (client_id, source_account_id, destination_account_id, "
                    "currency, amount, hold_transfer_id) "
                    "VALUES (:client_id, :source, :destination, :currency, :amount, :t) "
                    "RETURNING id"
                ),
                {
                    "client_id": client_id,
                    "source": source_account_id,
                    "destination": destination_account_id,
                    "currency": str(source.currency),
                    "amount": amount,
                    "t": transfer_id,
                },
            )
        ).scalar_one()
    )
    await session.execute(
        text("UPDATE accounts SET held = held + :amount WHERE id = :id"),
        {"amount": amount, "id": source_account_id},
    )

    await store_payload(
        session, client_id, idempotency_key, {"hold_id": hold_id, "transfer_id": transfer_id}
    )
    await record_audit(
        session,
        client_id=client_id,
        action="hold",
        transfer_id=transfer_id,
        idempotency_key=idempotency_key,
        details={
            "hold_id": hold_id,
            "source_account_id": source_account_id,
            "destination_account_id": destination_account_id,
            "amount": amount,
        },
    )
    return HoldResult(hold_id, transfer_id, "active")


# ----------------------------------------------------------------------- capture


async def capture_hold(
    session: AsyncSession, *, client_id: int, idempotency_key: str, hold_id: int
) -> HoldResult:
    try:
        result = await _capture_hold(
            session, client_id=client_id, idempotency_key=idempotency_key, hold_id=hold_id
        )
        # Deferred triggers (zero-sum check) fire here, at COMMIT.
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    return result


async def _capture_hold(
    session: AsyncSession, *, client_id: int, idempotency_key: str, hold_id: int
) -> HoldResult:
    replay = await claim_key(
        session, client_id, idempotency_key, request_digest(op="capture", hold_id=hold_id)
    )
    if replay is not None:
        return HoldResult(replay["hold_id"], replay["transfer_id"], "captured", replayed=True)

    hold = await _load_active_hold(session, client_id, hold_id)
    amount = int(hold.amount)
    source_id = int(hold.source_account_id)
    destination_id = int(hold.destination_account_id)
    with lock_timer("capture"):
        await session.execute(LOCK_ACCOUNTS_SQL, {"ids": sorted([source_id, destination_id])})

    transfer_id = await _insert_transfer(session, client_id, idempotency_key, "capture")
    # The reserved money leaves both the balance and the held amount, so the
    # available balance of the source does not change.
    source_balance = int(
        (
            await session.execute(
                text(
                    "UPDATE accounts SET balance = balance - :amount, held = held - :amount "
                    "WHERE id = :id RETURNING balance"
                ),
                {"amount": amount, "id": source_id},
            )
        ).scalar_one()
    )
    destination_balance = int(
        (
            await session.execute(
                text(
                    "UPDATE accounts SET balance = balance + :amount "
                    "WHERE id = :id RETURNING balance"
                ),
                {"amount": amount, "id": destination_id},
            )
        ).scalar_one()
    )
    await session.execute(
        text(
            "INSERT INTO entries (transfer_id, account_id, amount, currency, balance_after) "
            "VALUES (:t, :source, :neg, :cur, :source_balance), "
            "(:t, :destination, :pos, :cur, :destination_balance)"
        ),
        {
            "t": transfer_id,
            "source": source_id,
            "neg": -amount,
            "cur": str(hold.currency),
            "source_balance": source_balance,
            "destination": destination_id,
            "pos": amount,
            "destination_balance": destination_balance,
        },
    )
    await _settle_hold(session, hold_id, "captured", transfer_id)

    await store_payload(
        session, client_id, idempotency_key, {"hold_id": hold_id, "transfer_id": transfer_id}
    )
    await record_audit(
        session,
        client_id=client_id,
        action="capture",
        transfer_id=transfer_id,
        idempotency_key=idempotency_key,
        details={"hold_id": hold_id},
    )
    return HoldResult(hold_id, transfer_id, "captured")


# -------------------------------------------------------------------------- void


async def void_hold(
    session: AsyncSession, *, client_id: int, idempotency_key: str, hold_id: int
) -> HoldResult:
    try:
        result = await _void_hold(
            session, client_id=client_id, idempotency_key=idempotency_key, hold_id=hold_id
        )
        await session.commit()
    except Exception:
        await session.rollback()
        raise
    return result


async def _void_hold(
    session: AsyncSession, *, client_id: int, idempotency_key: str, hold_id: int
) -> HoldResult:
    replay = await claim_key(
        session, client_id, idempotency_key, request_digest(op="void", hold_id=hold_id)
    )
    if replay is not None:
        return HoldResult(replay["hold_id"], replay["transfer_id"], "voided", replayed=True)

    hold = await _load_active_hold(session, client_id, hold_id)
    transfer_id = await _insert_transfer(session, client_id, idempotency_key, "void")
    await session.execute(
        text("UPDATE accounts SET held = held - :amount WHERE id = :id"),
        {"amount": int(hold.amount), "id": int(hold.source_account_id)},
    )
    await _settle_hold(session, hold_id, "voided", transfer_id)

    await store_payload(
        session, client_id, idempotency_key, {"hold_id": hold_id, "transfer_id": transfer_id}
    )
    await record_audit(
        session,
        client_id=client_id,
        action="void",
        transfer_id=transfer_id,
        idempotency_key=idempotency_key,
        details={"hold_id": hold_id},
    )
    return HoldResult(hold_id, transfer_id, "voided")
