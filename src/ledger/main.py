from fastapi import FastAPI

from ledger.api.errors import register_error_handlers

app = FastAPI(title="Ledger")
register_error_handlers(app)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
