from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from ledger.db.models import ApiClient
from ledger.security import generate_api_key, hash_api_key


async def create_client(
    session: AsyncSession,
    *,
    name: str,
) -> tuple[int, str]:
    normalized_name = name.strip()

    if not 1 <= len(normalized_name) <= 100:
        raise ValueError("client name must contain 1-100 characters")

    api_key = generate_api_key()

    client = ApiClient(
        name=normalized_name,
        api_key_hash=hash_api_key(api_key),
    )

    session.add(client)

    try:
        await session.commit()
    except Exception:
        await session.rollback()
        raise

    return int(client.id), api_key
