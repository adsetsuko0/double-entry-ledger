from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI

from ledger.api.errors import STATUS_BY_ERROR, register_error_handlers
from ledger.domain.errors import (
    AccountNotFound,
    AlreadyReversed,
    CurrencyMismatch,
    HoldNotActive,
    HoldNotFound,
    IdempotencyKeyReused,
    InsufficientFunds,
    InvalidAmount,
    InvalidCurrency,
    InvalidCursor,
    InvalidFilter,
    LedgerError,
    SameAccountTransfer,
    TransferNotFound,
    TransferNotReversible,
)


@pytest.mark.parametrize(
    ("error", "status", "code"),
    [
        (AccountNotFound("x"), 404, "account_not_found"),
        (InsufficientFunds("x"), 422, "insufficient_funds"),
        (CurrencyMismatch("x"), 422, "currency_mismatch"),
        (InvalidAmount("x"), 422, "invalid_amount"),
        (InvalidCurrency("x"), 422, "invalid_currency"),
        (SameAccountTransfer("x"), 422, "same_account_transfer"),
        (IdempotencyKeyReused("x"), 409, "idempotency_key_reused"),
        (AlreadyReversed("x"), 409, "already_reversed"),
        (TransferNotFound("x"), 404, "transfer_not_found"),
        (TransferNotReversible("x"), 422, "transfer_not_reversible"),
        (HoldNotFound("x"), 404, "hold_not_found"),
        (HoldNotActive("x"), 409, "hold_not_active"),
        (InvalidCursor("x"), 422, "invalid_cursor"),
        (InvalidFilter("x"), 422, "invalid_filter"),
    ],
)
async def test_error_is_mapped_to_status_and_body(
    error: LedgerError, status: int, code: str
) -> None:
    app = FastAPI()
    register_error_handlers(app)

    @app.get("/boom")
    async def boom() -> None:
        raise error

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/boom")

    assert response.status_code == status
    assert response.json() == {"error": {"code": code, "message": "x"}}


def test_every_domain_error_has_a_status() -> None:
    missing = [cls for cls in LedgerError.__subclasses__() if cls not in STATUS_BY_ERROR]
    assert missing == []
