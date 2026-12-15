from fastapi import FastAPI

from ledger.api.accounts import router as accounts_router
from ledger.api.errors import register_error_handlers
from ledger.api.holds import router as holds_router
from ledger.api.middleware import RequestIdMiddleware
from ledger.api.transfers import router as transfers_router

app = FastAPI(
    title="Ledger",
    version="0.1.0",
    description=(
        "Double-entry ledger. Money is in integer minor units. Every state-changing "
        "request needs an `Idempotency-Key` header; a retry returns the stored result."
    ),
)
app.add_middleware(RequestIdMiddleware)
register_error_handlers(app)
app.include_router(accounts_router)
app.include_router(transfers_router)
app.include_router(holds_router)


@app.get("/health", tags=["service"])
async def health() -> dict[str, str]:
    return {"status": "ok"}
