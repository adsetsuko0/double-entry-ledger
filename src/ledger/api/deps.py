from typing import Annotated

import structlog
from fastapi import Depends, Header, Path, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ledger.api.errors import RateLimited, Unauthorized
from ledger.api.schemas import MAX_ROW_ID
from ledger.config import settings
from ledger.db.session import get_session
from ledger.ratelimit import TokenBucketLimiter, build_limiter
from ledger.security import hash_api_key

bearer_scheme = HTTPBearer(
    auto_error=False,
    description="API key created with `uv run python -m ledger.cli create-client`",
)

Session = Annotated[AsyncSession, Depends(get_session)]

AccountPath = Annotated[int, Path(gt=0, le=MAX_ROW_ID, description="Account id")]
TransferPath = Annotated[int, Path(gt=0, le=MAX_ROW_ID, description="Transfer id")]


HoldPath = Annotated[int, Path(gt=0, le=MAX_ROW_ID, description="Hold id")]

PageLimit = Annotated[int, Query(ge=1, le=200, description="Page size")]
PageCursor = Annotated[
    str | None,
    Query(max_length=200, description="Opaque cursor: the `next_cursor` of the previous page"),
]

IdempotencyKey = Annotated[
    str,
    Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=255,
        pattern=r"^[\x21-\x7e]+$",
        description="Unique per client and operation; a retry with the same key and body "
        "returns the stored result",
    ),
]


# Replaced by tests; None means "no rate limiting".
limiter: TokenBucketLimiter | None = build_limiter(
    settings.rate_limit_enabled, settings.rate_limit_per_second, settings.rate_limit_burst
)


async def current_client_id(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    session: Session,
) -> int:
    """Resolve the API key to a client id; missing and wrong keys get the same answer."""
    if credentials is None:
        raise Unauthorized
    row = (
        await session.execute(
            text("SELECT id FROM api_clients WHERE api_key_hash = :hash"),
            {"hash": hash_api_key(credentials.credentials)},
        )
    ).first()
    if row is None:
        raise Unauthorized
    client_id = int(row.id)
    structlog.contextvars.bind_contextvars(client_id=client_id)
    if limiter is not None:
        decision = limiter.check(client_id)
        if not decision.allowed:
            raise RateLimited(decision.retry_after)
    return client_id


CurrentClient = Annotated[int, Depends(current_client_id)]
