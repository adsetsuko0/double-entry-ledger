"""Mapping of errors to HTTP responses: one JSON shape for every error.

    {"error": {"code": "...", "message": "..."}}

Validation errors add a "fields" list. The domain layer knows nothing about HTTP;
the mapping lives here. Every handled error is also counted and its code is put into
the log line of the request.
"""

from __future__ import annotations

import math
from typing import cast

import structlog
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
from ledger.metrics import REJECTIONS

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


class RateLimited(Exception):  # noqa: N818
    """The client exceeded its request rate."""

    def __init__(self, retry_after: float) -> None:
        super().__init__("rate limit exceeded")
        self.retry_after = retry_after


def reject(code: str) -> None:
    """Count a handled error and let the log line of this request carry its code."""
    REJECTIONS.labels(code).inc()
    structlog.contextvars.bind_contextvars(error_code=code)


async def ledger_error_handler(request: Request, exc: Exception) -> JSONResponse:
    error = cast(LedgerError, exc)
    status = STATUS_BY_ERROR.get(type(error), 400)
    reject(error.code)
    return JSONResponse(
        status_code=status,
        content={"error": {"code": error.code, "message": error.message}},
    )


async def unauthorized_handler(request: Request, exc: Exception) -> JSONResponse:
    reject("unauthorized")
    return JSONResponse(
        status_code=401,
        content={"error": {"code": "unauthorized", "message": "missing or invalid API key"}},
        headers={"WWW-Authenticate": "Bearer"},
    )


async def rate_limited_handler(request: Request, exc: Exception) -> JSONResponse:
    error = cast(RateLimited, exc)
    reject("rate_limited")
    seconds = max(1, math.ceil(error.retry_after))
    return JSONResponse(
        status_code=429,
        content={
            "error": {
                "code": "rate_limited",
                "message": f"too many requests; retry after {seconds} s",
            }
        },
        headers={"Retry-After": str(seconds)},
    )


async def validation_error_handler(request: Request, exc: Exception) -> JSONResponse:
    error = cast(RequestValidationError, exc)
    # Only the location and the rule text: the submitted values are never echoed back.
    fields = [
        {"field": format_error_field(item["loc"]), "message": str(item["msg"])}
        for item in error.errors()
    ]
    reject("validation_error")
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


def format_error_field(loc: tuple[object, ...]) -> str:
    parts = [str(part) for part in loc]
    if parts and parts[0] == "header":
        parts = [parts[0], *[part.lower() for part in parts[1:]]]
    return ".".join(parts)


async def http_error_handler(request: Request, exc: Exception) -> JSONResponse:
    error = cast(StarletteHTTPException, exc)
    code = HTTP_ERROR_CODES.get(error.status_code, "http_error")
    reject(code)
    return JSONResponse(
        status_code=error.status_code,
        content={"error": {"code": code, "message": str(error.detail)}},
        headers=error.headers,
    )


async def unexpected_error_handler(request: Request, exc: Exception) -> JSONResponse:
    # The exception is logged and counted by AccessLogMiddleware, where the request id
    # is still known; the client only gets this generic answer.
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
    app.add_exception_handler(RateLimited, rate_limited_handler)
