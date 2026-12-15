from __future__ import annotations

import base64
from typing import Any

import httpx
import pytest

from ledger.services.pagination import MAX_ID, encode_cursor
from tests.api_helpers import (
    Headers,
    funded_account,
    get_statement,
    make_api_client,
    open_account,
    post_reversal,
    post_transfer,
    walk_statement,
)
from tests.service_helpers import Factory, fetch_rows

PAST = "2000-01-01T00:00:00Z"
FUTURE = "2100-01-01T00:00:00Z"


def b64(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


async def setup(api: httpx.AsyncClient, f: Factory, funds: int) -> tuple[Headers, int, int]:
    client_id, headers = await make_api_client(f)
    a = await funded_account(api, f, client_id, headers, funds)  # one entry on a
    b = await open_account(api, headers)
    return headers, a, b


async def entry_ids(f: Factory, account_id: int) -> list[int]:
    rows = await fetch_rows(
        f, "SELECT id FROM entries WHERE account_id = :a ORDER BY id DESC", a=account_id
    )
    return [int(row[0]) for row in rows]


async def make_transfers(
    api: httpx.AsyncClient, headers: Headers, a: int, b: int, count: int, prefix: str = "t"
) -> None:
    for i in range(count):
        response = await post_transfer(api, headers, f"{prefix}-{i}", a, b, 10)
        assert response.status_code == 201, response.text


async def test_statement_lists_entries_newest_first(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    f = session_factory
    headers, a, b = await setup(api, f, 1000)
    transfer_id = (await post_transfer(api, headers, "t1", a, b, 300)).json()["transfer_id"]

    response = await get_statement(api, headers, a)

    assert response.status_code == 200
    body = response.json()
    assert body["next_cursor"] is None
    newest, oldest = body["items"]
    assert set(newest) == {
        "id",
        "transfer_id",
        "kind",
        "amount",
        "currency",
        "balance_after",
        "created_at",
    }
    assert (
        newest["transfer_id"],
        newest["kind"],
        newest["amount"],
    ) == (transfer_id, "transfer", -300)
    assert (newest["balance_after"], newest["currency"]) == (700, "USD")
    assert (oldest["kind"], oldest["amount"], oldest["balance_after"]) == ("transfer", 1000, 1000)
    assert newest["id"] > oldest["id"]


async def test_an_account_without_entries_has_an_empty_statement(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    _, headers = await make_api_client(session_factory)
    account = await open_account(api, headers)

    body = (await get_statement(api, headers, account)).json()

    assert body == {"items": [], "next_cursor": None}


async def test_pagination_visits_every_entry_exactly_once(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    f = session_factory
    headers, a, b = await setup(api, f, 10_000)
    await make_transfers(api, headers, a, b, 8)  # 9 entries on a in total

    pages = await walk_statement(api, headers, a, limit=4)

    assert [len(page) for page in pages] == [4, 4, 1]
    items = [item for page in pages for item in page]
    assert [item["id"] for item in items] == await entry_ids(f, a)
    # The running balance is visible through the statement (newest first).
    for newer, older in zip(items, items[1:], strict=False):
        assert older["balance_after"] == newer["balance_after"] - newer["amount"]
    assert items[-1]["balance_after"] == items[-1]["amount"]


async def test_an_exact_multiple_of_the_page_size_has_no_empty_last_page(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    f = session_factory
    headers, a, b = await setup(api, f, 10_000)
    await make_transfers(api, headers, a, b, 5)  # 6 entries on a

    pages = await walk_statement(api, headers, a, limit=3)

    assert [len(page) for page in pages] == [3, 3]


async def test_pages_are_stable_while_new_entries_arrive(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    f = session_factory
    headers, a, b = await setup(api, f, 10_000)
    await make_transfers(api, headers, a, b, 5)  # 6 entries on a
    before = await entry_ids(f, a)

    first = (await get_statement(api, headers, a, limit=2)).json()
    await make_transfers(api, headers, a, b, 3, prefix="later")
    second = (await get_statement(api, headers, a, limit=2, cursor=first["next_cursor"])).json()

    assert [item["id"] for item in first["items"]] == before[:2]
    assert [item["id"] for item in second["items"]] == before[2:4]


async def test_filter_by_kind(api: httpx.AsyncClient, session_factory: Factory) -> None:
    f = session_factory
    headers, a, b = await setup(api, f, 1000)
    original = (await post_transfer(api, headers, "t1", a, b, 300)).json()["transfer_id"]
    assert (await post_reversal(api, headers, "r1", original)).status_code == 201

    kinds: dict[str, list[str]] = {}
    for kind in ("transfer", "reversal", "capture"):
        body = (await get_statement(api, headers, a, kind=kind)).json()
        kinds[kind] = [item["kind"] for item in body["items"]]

    assert kinds == {"transfer": ["transfer", "transfer"], "reversal": ["reversal"], "capture": []}
    pages = await walk_statement(api, headers, a, limit=1, kind="transfer")
    assert [len(page) for page in pages] == [1, 1]


async def test_an_unknown_kind_is_rejected(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    headers, a, _ = await setup(api, session_factory, 1000)

    response = await get_statement(api, headers, a, kind="hold")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"created_from": PAST}, 2),
        ({"created_to": FUTURE}, 2),
        ({"created_from": PAST, "created_to": FUTURE}, 2),
        ({"created_from": "2000-01-01T00:00:00+02:00"}, 2),
        ({"created_from": FUTURE}, 0),
        ({"created_to": PAST}, 0),
    ],
)
async def test_filter_by_period(
    api: httpx.AsyncClient,
    session_factory: Factory,
    params: dict[str, Any],
    expected: int,
) -> None:
    f = session_factory
    headers, a, b = await setup(api, f, 1000)
    await post_transfer(api, headers, "t1", a, b, 300)

    body = (await get_statement(api, headers, a, **params)).json()

    assert len(body["items"]) == expected


@pytest.mark.parametrize(
    "params",
    [{"created_from": "2026-01-01T00:00:00"}, {"created_to": "yesterday"}],
    ids=["no-timezone", "not-a-date"],
)
async def test_a_period_bound_must_be_a_date_with_a_timezone(
    api: httpx.AsyncClient, session_factory: Factory, params: dict[str, Any]
) -> None:
    headers, a, _ = await setup(api, session_factory, 1000)

    response = await get_statement(api, headers, a, **params)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


@pytest.mark.parametrize(
    "params",
    [
        {"created_from": FUTURE, "created_to": PAST},
        {"created_from": PAST, "created_to": PAST},
    ],
)
async def test_the_period_must_be_ordered(
    api: httpx.AsyncClient, session_factory: Factory, params: dict[str, Any]
) -> None:
    headers, a, _ = await setup(api, session_factory, 1000)

    response = await get_statement(api, headers, a, **params)

    assert (response.status_code, response.json()["error"]["code"]) == (422, "invalid_filter")


@pytest.mark.parametrize("limit", ["0", "201", "-1", "abc", ""])
async def test_the_page_size_is_validated(
    api: httpx.AsyncClient, session_factory: Factory, limit: str
) -> None:
    headers, a, _ = await setup(api, session_factory, 1000)

    response = await get_statement(api, headers, a, limit=limit)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


@pytest.mark.parametrize(
    "cursor",
    ["", "!!!", b64("not json"), b64('{"x": 1}'), b64('{"id": -5}'), b64('{"id": "7"}')],
    ids=["empty", "not-base64", "not-json", "no-id", "negative", "string-id"],
)
async def test_a_malformed_cursor_is_rejected(
    api: httpx.AsyncClient, session_factory: Factory, cursor: str
) -> None:
    headers, a, _ = await setup(api, session_factory, 1000)

    response = await get_statement(api, headers, a, cursor=cursor)

    assert (response.status_code, response.json()["error"]["code"]) == (422, "invalid_cursor")


async def test_a_cursor_cannot_reach_the_entries_of_other_accounts(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    f = session_factory
    headers, a, b = await setup(api, f, 1000)
    await post_transfer(api, headers, "t1", a, b, 300)

    body = (await get_statement(api, headers, b, limit=200, cursor=encode_cursor(MAX_ID))).json()

    ids = [item["id"] for item in body["items"]]
    assert ids == await entry_ids(f, b)
    assert not set(ids) & set(await entry_ids(f, a))


async def test_the_account_list_is_scoped_and_paginated(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    f = session_factory
    _, headers_a = await make_api_client(f, "a")
    _, headers_b = await make_api_client(f, "b")
    mine = [await open_account(api, headers_a) for _ in range(3)]
    theirs = [await open_account(api, headers_b) for _ in range(2)]

    everything = (await api.get("/v1/accounts", headers=headers_a)).json()
    first = (await api.get("/v1/accounts", params={"limit": 2}, headers=headers_a)).json()
    second = (
        await api.get(
            "/v1/accounts", params={"limit": 2, "cursor": first["next_cursor"]}, headers=headers_a
        )
    ).json()
    others = (await api.get("/v1/accounts", headers=headers_b)).json()

    assert [x["id"] for x in everything["items"]] == mine
    assert everything["next_cursor"] is None
    assert [x["id"] for x in first["items"]] == mine[:2]
    assert [x["id"] for x in second["items"]] == mine[2:]
    assert second["next_cursor"] is None
    assert [x["id"] for x in others["items"]] == theirs


async def test_the_account_list_of_a_new_client_is_empty_and_checks_the_cursor(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    _, headers = await make_api_client(session_factory)

    empty = (await api.get("/v1/accounts", headers=headers)).json()
    broken = await api.get("/v1/accounts", params={"cursor": "!!!"}, headers=headers)

    assert empty == {"items": [], "next_cursor": None}
    assert (broken.status_code, broken.json()["error"]["code"]) == (422, "invalid_cursor")
