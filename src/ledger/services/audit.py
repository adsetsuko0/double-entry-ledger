"""Append-only audit records for financial operations."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ledger.context import actor_var, request_id_var

AuditAction = Literal["transfer", "reversal", "hold", "capture", "void"]


async def record_audit(
    session: AsyncSession,
    *,
    client_id: int,
    action: AuditAction,
    transfer_id: int,
    idempotency_key: str,
    details: Mapping[str, object] | None = None,
) -> None:
    """Insert an audit record in the current financial transaction."""

    payload = json.dumps(dict(details or {}))

    await session.execute(
        text(
            """
            INSERT INTO audit_log (
                client_id,
                action,
                transfer_id,
                idempotency_key,
                request_id,
                actor,
                details
            )
            VALUES (
                :client_id,
                :action,
                :transfer_id,
                :idempotency_key,
                :request_id,
                :actor,
                CAST(:details AS jsonb)
            )
            """
        ),
        {
            "client_id": client_id,
            "action": action,
            "transfer_id": transfer_id,
            "idempotency_key": idempotency_key,
            "request_id": request_id_var.get(),
            "actor": actor_var.get(),
            "details": payload,
        },
    )
