"""Access log, HTTP metrics and the /metrics endpoint.

The middleware is a pure ASGI middleware on purpose: it runs in the same task as the
endpoint, so values bound to the logging context inside the endpoint are visible in its
final log line.
"""

from __future__ import annotations

import secrets
import time
from typing import Final

import structlog
from fastapi import APIRouter, Request, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ledger.api.errors import Unauthorized
from ledger.config import settings
from ledger.metrics import (
    HTTP_DURATION,
    HTTP_IN_PROGRESS,
    HTTP_REQUESTS,
    REJECTIONS,
    count_operation,
)

log = structlog.get_logger("ledger.access")

QUIET_ROUTES: Final = frozenset({"/health", "/metrics"})
MAX_LOGGED_PATH: Final = 200


def route_template(scope: Scope) -> str:
    """The route as declared ("/v1/accounts/{account_id}"), never the concrete path."""
    path = getattr(scope.get("route"), "path", None)
    return path if isinstance(path, str) else "unmatched"


class AccessLogMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        structlog.contextvars.clear_contextvars()
        method = str(scope["method"])
        status = 500

        async def send_and_remember_status(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
            await send(message)

        HTTP_IN_PROGRESS.inc()
        started = time.perf_counter()
        try:
            await self.app(scope, receive, send_and_remember_status)
        except Exception as exc:
            status = 500
            REJECTIONS.labels("internal_error").inc()
            structlog.contextvars.bind_contextvars(error_code="internal_error")
            log.error(
                "unhandled_exception", exc_info=exc, method=method, route=route_template(scope)
            )
            raise
        finally:
            elapsed = time.perf_counter() - started
            HTTP_IN_PROGRESS.dec()
            route = route_template(scope)
            HTTP_REQUESTS.labels(method, route, str(status)).inc()
            HTTP_DURATION.labels(method, route).observe(elapsed)
            if route not in QUIET_ROUTES:
                write = log.error if status >= 500 else log.info
                write(
                    "http_request",
                    method=method,
                    route=route,
                    path=str(scope.get("path", ""))[:MAX_LOGGED_PATH],
                    status=status,
                    duration_ms=round(elapsed * 1000, 2),
                )


def record_operation(
    operation: str, *, transfer_id: int, replayed: bool, hold_id: int | None = None
) -> None:
    """Count a committed money operation and put its ids into the request's log line."""
    count_operation(operation, replayed=replayed)
    fields: dict[str, object] = {
        "operation": operation,
        "transfer_id": transfer_id,
        "replayed": replayed,
    }
    if hold_id is not None:
        fields["hold_id"] = hold_id
    structlog.contextvars.bind_contextvars(**fields)


router = APIRouter()


@router.get("/metrics", include_in_schema=False)
async def read_metrics(request: Request) -> Response:
    token = settings.metrics_token or None
    if token is not None:
        scheme, _, supplied = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not secrets.compare_digest(
            supplied.encode(), token.encode()
        ):
            raise Unauthorized
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
