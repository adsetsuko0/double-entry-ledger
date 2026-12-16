from fastapi import FastAPI

from ledger.api.accounts import router as accounts_router
from ledger.api.errors import register_error_handlers
from ledger.api.holds import router as holds_router
from ledger.api.middleware import RequestIdMiddleware
from ledger.api.observability import AccessLogMiddleware
from ledger.api.observability import router as metrics_router
from ledger.api.transfers import router as transfers_router
from ledger.config import settings
from ledger.db.session import engine
from ledger.logging_config import configure_logging
from ledger.metrics import register_pool_metrics

configure_logging(level=settings.log_level, json_logs=settings.log_json)
register_pool_metrics(
    engine.sync_engine.pool, capacity=settings.db_pool_size + settings.db_max_overflow
)

app = FastAPI(
    title="Ledger",
    version="0.1.0",
    description=(
        "Double-entry ledger. Money is in integer minor units. Every state-changing "
        "request needs an `Idempotency-Key` header; a retry returns the stored result."
    ),
)
# The last middleware added is the outermost one: the request id is set before the
# access log runs and is still set when the access log writes its line.
app.add_middleware(AccessLogMiddleware)
app.add_middleware(RequestIdMiddleware)
register_error_handlers(app)
app.include_router(accounts_router)
app.include_router(transfers_router)
app.include_router(holds_router)
if settings.metrics_enabled:
    app.include_router(metrics_router)


@app.get("/health", tags=["service"])
async def health() -> dict[str, str]:
    return {"status": "ok"}
