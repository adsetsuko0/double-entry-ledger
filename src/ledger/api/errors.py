"""Mapping of errors to HTTP responses: one JSON shape for every error.

    {"error": {"code": "...", "message": "..."}}

Validation errors add a "fields" list. The domain layer knows nothing about HTTP;
the mapping lives here.
"""

from __future__ import annotations

from typing import cast

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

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

STATUS_BY_ERROR: dict[type[LedgerError], int] = {
    AccountNotFound: 404,
    TransferNotFound: 404,
    HoldNotFound: 404,
    AlreadyReversed: 409,
    IdempotencyKeyReused: 409,
    HoldNotActive: 409,
    InsufficientFunds: 422,
    CurrencyMismatch: 422,
    InvalidAmount: 422,
    InvalidCurrency: 422,
    SameAccountTransfer: 422,
    TransferNotReversible: 422,
    InvalidCursor: 422,
    InvalidFilter: 422,
}

HTTP_ERROR_CODES = {404: "not_found", 405: "method_not_allowed"}


class Unauthorized(Exception):  # noqa: N818
    """Missing or invalid API key (the same answer in both cases)."""


async def ledger_error_handler(request: Request, exc: Exception) -> JSONResponse:
    error = cast(LedgerError, exc)
    status = STATUS_BY_ERROR.get(type(error), 400)
    return JSONResponse(
        status_code=status,
        content={"error": {"code": error.code, "message": error.message}},
    )


async def unauthorized_handler(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=401,
        content={"error": {"code": "unauthorized", "message": "missing or invalid API key"}},
        headers={"WWW-Authenticate": "Bearer"},
    )


async def validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    error = cast(RequestValidationError, exc)

    fields: list[dict[str, str]] = []
    for item in error.errors():
        location = [str(part) for part in item["loc"]]

        if location and location[0] == "header":
            location[1:] = [part.lower() for part in location[1:]]

        fields.append(
            {
                "field": ".".join(location),
                "message": str(item["msg"]),
            }
        )

    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "code": "validation_error",
                "message": "the request is invalid",
                "fields": fields,
            }
        },
    )


async def http_error_handler(request: Request, exc: Exception) -> JSONResponse:
    error = cast(StarletteHTTPException, exc)
    code = HTTP_ERROR_CODES.get(error.status_code, "http_error")
    return JSONResponse(
        status_code=error.status_code,
        content={"error": {"code": code, "message": str(error.detail)}},
        headers=error.headers,
    )


async def unexpected_error_handler(request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(
        status_code=500,
        content={"error": {"code": "internal_error", "message": "internal server error"}},
    )


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(LedgerError, ledger_error_handler)
    app.add_exception_handler(Unauthorized, unauthorized_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_error_handler)
    app.add_exception_handler(Exception, unexpected_error_handler)
