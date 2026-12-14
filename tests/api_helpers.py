from __future__ import annotations

import httpx
from sqlalchemy import text

from ledger.security import generate_api_key, hash_api_key
from tests.service_helpers import Factory, fund, seed_system_account

Headers = dict[str, str]


async def make_api_client(factory: Factory, name: str = "client") -> tuple[int, Headers]:
    """Insert an API client; return its id and ready-to-use auth headers."""
    key = generate_api_key()
    async with factory() as session:
        client_id = (
            await session.execute(
                text("INSERT INTO api_clients (name, api_key_hash) VALUES (:n, :h) RETURNING id"),
                {"n": name, "h": hash_api_key(key)},
            )
        ).scalar_one()
        await session.commit()
    return int(client_id), {"Authorization": f"Bearer {key}"}


async def open_account(api: httpx.AsyncClient, headers: Headers, currency: str = "USD") -> int:
    response = await api.post("/v1/accounts", json={"currency": currency}, headers=headers)
    assert response.status_code == 201, response.text
    return int(response.json()["id"])


async def funded_account(
    api: httpx.AsyncClient, factory: Factory, client_id: int, headers: Headers, amount: int
) -> int:
    """Open an account through the API and fund it from a system account."""
    system = await seed_system_account(factory)
    account = await open_account(api, headers)
    await fund(factory, client_id, system, account, amount)
    return account


async def post_transfer(
    api: httpx.AsyncClient, headers: Headers, key: str, src: int, dst: int, amount: int
) -> httpx.Response:
    return await api.post(
        "/v1/transfers",
        json={"from_account_id": src, "to_account_id": dst, "amount": amount},
        headers={**headers, "Idempotency-Key": key},
    )


async def post_reversal(
    api: httpx.AsyncClient, headers: Headers, key: str, transfer_id: int
) -> httpx.Response:
    return await api.post(
        f"/v1/transfers/{transfer_id}/reversal", headers={**headers, "Idempotency-Key": key}
    )
