"""Mapping of domain errors to HTTP responses.

The domain layer knows nothing about HTTP; the mapping lives here.
"""

from __future__ import annotations

from typing import cast

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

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
    LedgerError,
    SameAccountTransfer,
    TransferNotFound,
    TransferNotReversible,
)

STATUS_BY_ERROR: dict[type[LedgerError], int] = {
    AccountNotFound: 404,
    TransferNotFound: 404,
    AlreadyReversed: 409,
    IdempotencyKeyReused: 409,
    InsufficientFunds: 422,
    CurrencyMismatch: 422,
    InvalidAmount: 422,
    InvalidCurrency: 422,
    SameAccountTransfer: 422,
    TransferNotReversible: 422,
    HoldNotFound: 404,
    HoldNotActive: 409,
}


async def ledger_error_handler(request: Request, exc: Exception) -> JSONResponse:
    error = cast(LedgerError, exc)
    status = STATUS_BY_ERROR.get(type(error), 400)
    return JSONResponse(
        status_code=status,
        content={"error": {"code": error.code, "message": error.message}},
    )


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(LedgerError, ledger_error_handler)
