"""Idempotency keys for operations whose response is a small dictionary of integers.

transfers.py and reversals.py keep their own copies of this logic; unifying them is
a candidate refactoring.
"""

from __future__ import annotations

import json

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ledger.domain.errors import IdempotencyKeyReused


async def claim_key(
    session: AsyncSession, client_id: int, key: str, digest: str
) -> dict[str, int] | None:
    """Return None if this request owns the key, or the stored response of the first one.

    ON CONFLICT DO NOTHING waits for a concurrent transaction that holds the same key,
    so afterwards that transaction has either committed (we replay its response) or
    rolled back (we own the key).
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
    return stored


async def store_payload(
    session: AsyncSession, client_id: int, key: str, payload: dict[str, int]
) -> None:
    await session.execute(
        text(
            "UPDATE idempotency_keys SET response = CAST(:response AS jsonb) "
            "WHERE client_id = :client_id AND key = :key"
        ),
        {"response": json.dumps(payload), "client_id": client_id, "key": key},
    )
