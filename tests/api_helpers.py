from __future__ import annotations

from typing import Any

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


async def get_statement(
    api: httpx.AsyncClient, headers: Headers, account_id: int, **params: Any
) -> httpx.Response:
    return await api.get(f"/v1/accounts/{account_id}/entries", params=params, headers=headers)


async def walk_statement(
    api: httpx.AsyncClient, headers: Headers, account_id: int, limit: int, **filters: Any
) -> list[list[dict[str, Any]]]:
    """Follow next_cursor to the end and return the pages (each a list of items)."""
    pages: list[list[dict[str, Any]]] = []
    cursor: str | None = None
    while True:
        params: dict[str, Any] = {"limit": limit, **filters}
        if cursor is not None:
            params["cursor"] = cursor
        response = await get_statement(api, headers, account_id, **params)
        assert response.status_code == 200, response.text
        body = response.json()
        pages.append(body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            return pages
        assert len(pages) < 1000, "pagination does not terminate"


async def post_hold(
    api: httpx.AsyncClient, headers: Headers, key: str, src: int, dst: int, amount: int
) -> httpx.Response:
    return await api.post(
        "/v1/holds",
        json={"source_account_id": src, "destination_account_id": dst, "amount": amount},
        headers={**headers, "Idempotency-Key": key},
    )


async def post_capture(
    api: httpx.AsyncClient, headers: Headers, key: str, hold_id: int
) -> httpx.Response:
    return await api.post(
        f"/v1/holds/{hold_id}/capture", headers={**headers, "Idempotency-Key": key}
    )


async def post_void(
    api: httpx.AsyncClient, headers: Headers, key: str, hold_id: int
) -> httpx.Response:
    return await api.post(f"/v1/holds/{hold_id}/void", headers={**headers, "Idempotency-Key": key})
