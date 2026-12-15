from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest

from tests.api_helpers import (
    Headers,
    funded_account,
    get_statement,
    make_api_client,
    open_account,
    post_capture,
    post_hold,
    post_transfer,
    post_void,
)
from tests.service_helpers import Factory, count_rows

Settle = Callable[[httpx.AsyncClient, Headers, str, int], Awaitable[httpx.Response]]
SETTLE: dict[str, Settle] = {"capture": post_capture, "void": post_void}


async def setup(api: httpx.AsyncClient, f: Factory, funds: int = 1000) -> tuple[Headers, int, int]:
    client_id, headers = await make_api_client(f)
    a = await funded_account(api, f, client_id, headers, funds)
    b = await open_account(api, headers)
    return headers, a, b


async def account(api: httpx.AsyncClient, headers: Headers, account_id: int) -> dict[str, Any]:
    response = await api.get(f"/v1/accounts/{account_id}", headers=headers)
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    return body


async def test_a_hold_reserves_money_without_moving_it(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    headers, a, b = await setup(api, session_factory)

    response = await post_hold(api, headers, "h1", a, b, 300)

    assert response.status_code == 201
    body = response.json()
    assert (body["status"], body["replayed"]) == ("active", False)
    mine = await account(api, headers, a)
    assert (mine["balance"], mine["held"], mine["available"]) == (1000, 300, 700)
    assert (await account(api, headers, b))["balance"] == 0
    detail = (await api.get(f"/v1/holds/{body['hold_id']}", headers=headers)).json()
    assert (
        detail["status"],
        detail["amount"],
        detail["settle_transfer_id"],
    ) == ("active", 300, None)
    assert (detail["source_account_id"], detail["destination_account_id"]) == (a, b)
    statement = (await get_statement(api, headers, a)).json()
    assert len(statement["items"]) == 1  # only the funding: a hold moves no money


async def test_held_money_cannot_be_transferred(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    headers, a, b = await setup(api, session_factory)
    await post_hold(api, headers, "h1", a, b, 300)

    too_much = await post_transfer(api, headers, "t1", a, b, 800)
    allowed = await post_transfer(api, headers, "t2", a, b, 700)

    assert (too_much.status_code, too_much.json()["error"]["code"]) == (422, "insufficient_funds")
    assert allowed.status_code == 201


async def test_a_hold_cannot_exceed_the_available_funds(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    headers, a, b = await setup(api, session_factory)
    await post_hold(api, headers, "h1", a, b, 600)

    response = await post_hold(api, headers, "h2", a, b, 401)

    assert (response.status_code, response.json()["error"]["code"]) == (422, "insufficient_funds")


async def test_capture_moves_the_held_money(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    headers, a, b = await setup(api, session_factory)
    hold_id = (await post_hold(api, headers, "h1", a, b, 300)).json()["hold_id"]

    response = await post_capture(api, headers, "c1", hold_id)

    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["hold_id"], body["replayed"]) == ("captured", hold_id, False)
    mine = await account(api, headers, a)
    assert (mine["balance"], mine["held"], mine["available"]) == (700, 0, 700)
    assert (await account(api, headers, b))["balance"] == 300
    detail = (await api.get(f"/v1/holds/{hold_id}", headers=headers)).json()
    assert detail["status"] == "captured"
    assert detail["settle_transfer_id"] == body["transfer_id"]
    assert detail["settled_at"] is not None
    newest = (await get_statement(api, headers, a, limit=1)).json()["items"][0]
    assert (newest["kind"], newest["amount"], newest["balance_after"]) == ("capture", -300, 700)


async def test_void_releases_the_held_money(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    headers, a, b = await setup(api, session_factory)
    hold_id = (await post_hold(api, headers, "h1", a, b, 300)).json()["hold_id"]

    response = await post_void(api, headers, "v1", hold_id)

    assert response.status_code == 200
    assert response.json()["status"] == "voided"
    mine = await account(api, headers, a)
    assert (mine["balance"], mine["held"], mine["available"]) == (1000, 0, 1000)
    assert (await account(api, headers, b))["balance"] == 0
    assert (await post_transfer(api, headers, "t1", a, b, 1000)).status_code == 201


async def test_every_hold_operation_is_idempotent(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    headers, a, b = await setup(api, session_factory)

    first = await post_hold(api, headers, "h1", a, b, 300)
    again = await post_hold(api, headers, "h1", a, b, 300)
    hold_id = first.json()["hold_id"]
    captured = await post_capture(api, headers, "c1", hold_id)
    captured_again = await post_capture(api, headers, "c1", hold_id)
    second = (await post_hold(api, headers, "h2", a, b, 100)).json()["hold_id"]
    voided = await post_void(api, headers, "v1", second)
    voided_again = await post_void(api, headers, "v1", second)

    assert "idempotent-replayed" not in first.headers
    for original, replay in ((first, again), (captured, captured_again), (voided, voided_again)):
        assert replay.headers["idempotent-replayed"] == "true"
        assert replay.json() == {**original.json(), "replayed": True}
    assert (await account(api, headers, a))["balance"] == 700
    assert (await account(api, headers, a))["held"] == 0


@pytest.mark.parametrize(
    ("first", "second"),
    [("capture", "capture"), ("capture", "void"), ("void", "capture"), ("void", "void")],
)
async def test_a_settled_hold_cannot_be_settled_again(
    api: httpx.AsyncClient, session_factory: Factory, first: str, second: str
) -> None:
    headers, a, b = await setup(api, session_factory)
    hold_id = (await post_hold(api, headers, "h1", a, b, 300)).json()["hold_id"]

    assert (await SETTLE[first](api, headers, "k1", hold_id)).status_code == 200
    response = await SETTLE[second](api, headers, "k2", hold_id)

    assert (response.status_code, response.json()["error"]["code"]) == (409, "hold_not_active")


async def test_a_key_cannot_be_used_for_another_operation(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    headers, a, b = await setup(api, session_factory)
    hold_id = (await post_hold(api, headers, "k", a, b, 300)).json()["hold_id"]

    response = await post_capture(api, headers, "k", hold_id)

    assert (response.status_code, response.json()["error"]["code"]) == (
        409,
        "idempotency_key_reused",
    )
    assert (await account(api, headers, a))["held"] == 300


@pytest.mark.parametrize(
    "body",
    [
        {"source_account_id": 1, "destination_account_id": 2, "amount": 0},
        {"source_account_id": 1, "destination_account_id": 2, "amount": "100"},
        {"source_account_id": 1, "destination_account_id": 2, "amount": 10.5},
        {"source_account_id": 1, "destination_account_id": 2},
        {"source_account_id": 1, "destination_account_id": 2, "amount": 5, "client_id": 9},
        {"source_account_id": 2**63, "destination_account_id": 2, "amount": 5},
    ],
    ids=["zero", "string", "float", "missing-amount", "extra-field", "id-beyond-bigint"],
)
async def test_invalid_hold_bodies_are_rejected(
    api: httpx.AsyncClient, session_factory: Factory, body: dict[str, object]
) -> None:
    _, headers = await make_api_client(session_factory)

    response = await api.post("/v1/holds", json=body, headers={**headers, "Idempotency-Key": "k"})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert await count_rows(session_factory, "SELECT count(*) FROM holds") == 0


async def test_a_hold_needs_two_different_accounts(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    headers, a, _ = await setup(api, session_factory)

    response = await post_hold(api, headers, "h1", a, a, 10)

    assert (response.status_code, response.json()["error"]["code"]) == (
        422,
        "same_account_transfer",
    )


async def test_unknown_holds_are_not_found(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    _, headers = await make_api_client(session_factory)

    responses = [
        await api.get("/v1/holds/999999", headers=headers),
        await post_capture(api, headers, "c1", 999_999),
        await post_void(api, headers, "v1", 999_999),
    ]
    huge = await api.get("/v1/holds/99999999999999999999", headers=headers)

    for response in responses:
        assert (response.status_code, response.json()["error"]["code"]) == (404, "hold_not_found")
    assert (huge.status_code, huge.json()["error"]["code"]) == (422, "validation_error")


@pytest.mark.concurrency
async def test_20_parallel_captures_with_different_keys(
    api_concurrent: httpx.AsyncClient, concurrent_factory: Factory
) -> None:
    f = concurrent_factory
    headers, a, b = await setup(api_concurrent, f, 5000)
    hold_id = (await post_hold(api_concurrent, headers, "h1", a, b, 300)).json()["hold_id"]

    responses = await asyncio.gather(
        *(post_capture(api_concurrent, headers, f"c{i}", hold_id) for i in range(20))
    )

    assert sorted(r.status_code for r in responses) == [200] + [409] * 19
    assert {r.json()["error"]["code"] for r in responses if r.status_code == 409} == {
        "hold_not_active"
    }
    assert (await account(api_concurrent, headers, a))["balance"] == 4700
    assert (await account(api_concurrent, headers, b))["balance"] == 300
    assert await count_rows(f, "SELECT count(*) FROM transfers WHERE kind = 'capture'") == 1


@pytest.mark.concurrency
async def test_20_parallel_identical_captures_create_one_capture(
    api_concurrent: httpx.AsyncClient, concurrent_factory: Factory
) -> None:
    f = concurrent_factory
    headers, a, b = await setup(api_concurrent, f, 5000)
    hold_id = (await post_hold(api_concurrent, headers, "h1", a, b, 300)).json()["hold_id"]

    responses = await asyncio.gather(
        *(post_capture(api_concurrent, headers, "same", hold_id) for _ in range(20))
    )

    assert [r.status_code for r in responses] == [200] * 20
    assert len({r.json()["transfer_id"] for r in responses}) == 1
    assert sum("idempotent-replayed" in r.headers for r in responses) == 19
    assert (await account(api_concurrent, headers, b))["balance"] == 300
    assert await count_rows(f, "SELECT count(*) FROM transfers WHERE kind = 'capture'") == 1
