from __future__ import annotations

import asyncio
import re

import httpx
import pytest

import ledger.api.transfers as transfers_api
from ledger.main import app
from tests.api_helpers import (
    funded_account,
    make_api_client,
    open_account,
    post_reversal,
    post_transfer,
)
from tests.service_helpers import Factory, balance_of, count_rows, fetch_rows

REQUEST_ID = re.compile(r"[0-9a-f]{32}")


# ------------------------------------------------------------------ authentication


async def test_health_is_public(api: httpx.AsyncClient) -> None:
    assert (await api.get("/health")).status_code == 200


def test_every_v1_operation_requires_authentication() -> None:
    operations = [
        (method, path, operation)
        for path, item in app.openapi()["paths"].items()
        if path.startswith("/v1/")
        for method, operation in item.items()
    ]
    assert operations
    assert [(m, p) for m, p, op in operations if not op.get("security")] == []


PROTECTED = [
    ("POST", "/v1/accounts", {"currency": "USD"}),
    ("GET", "/v1/accounts/1", None),
    ("POST", "/v1/transfers", {"from_account_id": 1, "to_account_id": 2, "amount": 1}),
    ("GET", "/v1/transfers/1", None),
    ("POST", "/v1/transfers/1/reversal", None),
    ("GET", "/v1/accounts", None),
    ("GET", "/v1/accounts/1/entries", None),
    ("POST", "/v1/holds", {"source_account_id": 1, "destination_account_id": 2, "amount": 1}),
    ("GET", "/v1/holds/1", None),
    ("POST", "/v1/holds/1/capture", None),
    ("POST", "/v1/holds/1/void", None),
]


@pytest.mark.parametrize(("method", "url", "body"), PROTECTED)
@pytest.mark.parametrize(
    "credentials",
    [
        {},
        {"Authorization": "Bearer lk_wrong"},
        {"Authorization": "Basic abc"},
        {"Authorization": "Bearer"},
    ],
    ids=["no-header", "wrong-key", "wrong-scheme", "empty-token"],
)
async def test_missing_or_invalid_key_is_rejected(
    api: httpx.AsyncClient,
    method: str,
    url: str,
    body: dict[str, object] | None,
    credentials: dict[str, str],
) -> None:
    response = await api.request(
        method, url, json=body, headers={**credentials, "Idempotency-Key": "k"}
    )

    assert response.status_code == 401
    assert response.json() == {
        "error": {"code": "unauthorized", "message": "missing or invalid API key"}
    }
    assert response.headers["www-authenticate"] == "Bearer"


# ---------------------------------------------------------------------- accounts


async def test_create_and_read_account(api: httpx.AsyncClient, session_factory: Factory) -> None:
    _, headers = await make_api_client(session_factory)

    created = await api.post("/v1/accounts", json={"currency": "USD"}, headers=headers)

    assert created.status_code == 201
    body = created.json()
    assert set(body) == {"id", "currency", "balance", "held", "available", "created_at"}
    assert (body["currency"], body["balance"], body["held"], body["available"]) == ("USD", 0, 0, 0)
    got = await api.get(f"/v1/accounts/{body['id']}", headers=headers)
    assert (got.status_code, got.json()) == (200, body)


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"currency": "usd"},
        {"currency": "USDX"},
        {"currency": 5},
        {"currency": "USD", "allow_negative": True},
        {"currency": "USD", "client_id": 7},
    ],
    ids=["empty", "lowercase", "too-long", "not-a-string", "allow-negative", "client-id"],
)
async def test_account_creation_rejects_invalid_or_extra_fields(
    api: httpx.AsyncClient, session_factory: Factory, payload: dict[str, object]
) -> None:
    _, headers = await make_api_client(session_factory)

    response = await api.post("/v1/accounts", json=payload, headers=headers)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"
    assert await count_rows(session_factory, "SELECT count(*) FROM accounts") == 0


async def test_huge_ids_are_validation_errors_not_crashes(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    _, headers = await make_api_client(session_factory)

    response = await api.get("/v1/accounts/99999999999999999999", headers=headers)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


# --------------------------------------------------------------------- transfers


async def test_transfer_moves_money_and_is_audited(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    f = session_factory
    client_id, headers = await make_api_client(f)
    a = await funded_account(api, f, client_id, headers, 1000)
    b = await open_account(api, headers)

    response = await post_transfer(api, headers, "k1", a, b, 300)

    assert response.status_code == 201
    body = response.json()
    assert (body["from_balance"], body["to_balance"], body["replayed"]) == (700, 300, False)
    assert (await api.get(f"/v1/accounts/{a}", headers=headers)).json()["balance"] == 700
    assert (await api.get(f"/v1/accounts/{b}", headers=headers)).json()["balance"] == 300

    request_id = response.headers["x-request-id"]
    assert REQUEST_ID.fullmatch(request_id)
    audit = await fetch_rows(
        f,
        "SELECT request_id, actor, action FROM audit_log WHERE transfer_id = :t",
        t=body["transfer_id"],
    )
    assert audit == [(request_id, "api", "transfer")]


async def test_replay_returns_the_same_result_and_marks_it(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    f = session_factory
    client_id, headers = await make_api_client(f)
    a = await funded_account(api, f, client_id, headers, 1000)
    b = await open_account(api, headers)

    first = await post_transfer(api, headers, "k1", a, b, 300)
    again = await post_transfer(api, headers, "k1", a, b, 300)

    assert (first.status_code, again.status_code) == (201, 201)
    assert "idempotent-replayed" not in first.headers
    assert again.headers["idempotent-replayed"] == "true"
    assert again.json() == {**first.json(), "replayed": True}
    assert await balance_of(f, a) == 700


async def test_same_key_with_another_body_is_a_conflict(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    f = session_factory
    client_id, headers = await make_api_client(f)
    a = await funded_account(api, f, client_id, headers, 1000)
    b = await open_account(api, headers)
    await post_transfer(api, headers, "k1", a, b, 300)

    response = await post_transfer(api, headers, "k1", a, b, 400)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "idempotency_key_reused"
    assert await balance_of(f, a) == 700


async def test_the_same_key_of_two_clients_does_not_collide(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    f = session_factory
    ids: list[int] = []
    for name in ("one", "two"):
        client_id, headers = await make_api_client(f, name)
        a = await funded_account(api, f, client_id, headers, 1000)
        b = await open_account(api, headers)
        response = await post_transfer(api, headers, "shared-key", a, b, 100)
        assert response.status_code == 201
        assert response.json()["replayed"] is False
        transfer_id = response.json()["transfer_id"]
        assert isinstance(transfer_id, int)
        ids.append(transfer_id)

    assert ids[0] != ids[1]


@pytest.mark.parametrize(
    "body",
    [
        {"from_account_id": 1, "to_account_id": 2, "amount": 0},
        {"from_account_id": 1, "to_account_id": 2, "amount": -5},
        {"from_account_id": 1, "to_account_id": 2, "amount": 10.5},
        {"from_account_id": 1, "to_account_id": 2, "amount": "100"},
        {"from_account_id": 1, "to_account_id": 2, "amount": True},
        {"from_account_id": 1, "to_account_id": 2, "amount": 10**16},
        {"from_account_id": 0, "to_account_id": 2, "amount": 5},
        {"from_account_id": 1, "to_account_id": 2**63, "amount": 5},
        {"from_account_id": 1, "to_account_id": 2},
        {"from_account_id": 1, "to_account_id": 2, "amount": 5, "client_id": 9},
    ],
    ids=[
        "zero",
        "negative",
        "float",
        "string",
        "boolean",
        "too-large",
        "zero-id",
        "id-beyond-bigint",
        "missing-amount",
        "extra-field",
    ],
)
async def test_invalid_transfer_bodies_are_rejected(
    api: httpx.AsyncClient, session_factory: Factory, body: dict[str, object]
) -> None:
    _, headers = await make_api_client(session_factory)

    response = await api.post(
        "/v1/transfers", json=body, headers={**headers, "Idempotency-Key": "k"}
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


@pytest.mark.parametrize(
    "key",
    [None, "", "has space", "x" * 256],
    ids=["missing", "empty", "space", "long"],
)
async def test_the_idempotency_key_is_required_and_validated(
    api: httpx.AsyncClient, session_factory: Factory, key: str | None
) -> None:
    f = session_factory
    client_id, headers = await make_api_client(f)
    a = await funded_account(api, f, client_id, headers, 1000)
    b = await open_account(api, headers)
    request_headers = dict(headers) if key is None else {**headers, "Idempotency-Key": key}

    response = await api.post(
        "/v1/transfers",
        json={"from_account_id": a, "to_account_id": b, "amount": 1},
        headers=request_headers,
    )

    assert response.status_code == 422
    print(response.json())
    assert any("idempotency-key" in field["field"] for field in response.json()["error"]["fields"])
    assert await balance_of(f, a) == 1000


async def test_business_errors_use_the_common_format(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    f = session_factory
    client_id, headers = await make_api_client(f)
    a = await funded_account(api, f, client_id, headers, 100)
    b = await open_account(api, headers)

    poor = await post_transfer(api, headers, "k1", a, b, 500)
    same = await post_transfer(api, headers, "k2", a, a, 10)
    missing = await post_transfer(api, headers, "k3", a, 999_999, 10)

    assert (poor.status_code, poor.json()["error"]["code"]) == (422, "insufficient_funds")
    assert (same.status_code, same.json()["error"]["code"]) == (422, "same_account_transfer")
    assert (missing.status_code, missing.json()["error"]["code"]) == (404, "account_not_found")
    assert await balance_of(f, a) == 100


async def test_read_a_transfer_with_its_entries(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    f = session_factory
    client_id, headers = await make_api_client(f)
    a = await funded_account(api, f, client_id, headers, 1000)
    b = await open_account(api, headers)
    created = (await post_transfer(api, headers, "k1", a, b, 300)).json()

    response = await api.get(f"/v1/transfers/{created['transfer_id']}", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert (body["id"], body["kind"], body["reverses_transfer_id"]) == (
        created["transfer_id"],
        "transfer",
        None,
    )
    assert [(e["account_id"], e["amount"], e["balance_after"]) for e in body["entries"]] == [
        (a, -300, 700),
        (b, 300, 300),
    ]


# -------------------------------------------------------------------- reversals


async def test_reversal_through_the_api(api: httpx.AsyncClient, session_factory: Factory) -> None:
    f = session_factory
    client_id, headers = await make_api_client(f)
    a = await funded_account(api, f, client_id, headers, 1000)
    b = await open_account(api, headers)
    original = (await post_transfer(api, headers, "t1", a, b, 300)).json()["transfer_id"]

    first = await post_reversal(api, headers, "r1", original)
    again = await post_reversal(api, headers, "r1", original)
    second = await post_reversal(api, headers, "r2", original)

    assert first.status_code == 201
    assert again.json() == {**first.json(), "replayed": True}
    assert again.headers["idempotent-replayed"] == "true"
    assert (second.status_code, second.json()["error"]["code"]) == (409, "already_reversed")
    assert await balance_of(f, a) == 1000
    assert await balance_of(f, b) == 0
    detail = await api.get(f"/v1/transfers/{first.json()['transfer_id']}", headers=headers)
    assert (detail.json()["kind"], detail.json()["reverses_transfer_id"]) == ("reversal", original)


# -------------------------------------------------------------------- request id


async def test_valid_request_id_is_kept_and_invalid_one_replaced(api: httpx.AsyncClient) -> None:
    kept = await api.get("/health", headers={"X-Request-ID": "trace-123"})
    replaced = await api.get("/health", headers={"X-Request-ID": "bad id with spaces"})

    assert kept.headers["x-request-id"] == "trace-123"
    assert REQUEST_ID.fullmatch(replaced.headers["x-request-id"])


# ---------------------------------------------------------------- error formats


async def test_unknown_route_and_method_use_the_common_format(api: httpx.AsyncClient) -> None:
    missing = await api.get("/nope")
    wrong_method = await api.delete("/v1/accounts")

    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "not_found"
    assert wrong_method.status_code == 405
    assert wrong_method.json()["error"]["code"] == "method_not_allowed"


async def test_unexpected_errors_do_not_leak_details(
    api: httpx.AsyncClient, session_factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = session_factory
    client_id, headers = await make_api_client(f)
    a = await funded_account(api, f, client_id, headers, 1000)
    b = await open_account(api, headers)

    async def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(transfers_api, "transfer", boom)
    response = await post_transfer(api, headers, "k1", a, b, 10)

    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "internal_error", "message": "internal server error"}
    }
    assert "secret" not in response.text
    assert await balance_of(f, a) == 1000


# ------------------------------------------------------------------ concurrency


@pytest.mark.concurrency
async def test_20_parallel_identical_requests_create_one_transfer(
    api_concurrent: httpx.AsyncClient, concurrent_factory: Factory
) -> None:
    f = concurrent_factory
    client_id, headers = await make_api_client(f)
    a = await funded_account(api_concurrent, f, client_id, headers, 5000)
    b = await open_account(api_concurrent, headers)

    responses = await asyncio.gather(
        *(post_transfer(api_concurrent, headers, "same", a, b, 100) for _ in range(20))
    )

    assert [r.status_code for r in responses] == [201] * 20
    assert len({r.json()["transfer_id"] for r in responses}) == 1
    assert sum("idempotent-replayed" in r.headers for r in responses) == 19
    assert await balance_of(f, a) == 4900
    sql = "SELECT count(*) FROM transfers WHERE idempotency_key = 'same'"
    assert await count_rows(f, sql) == 1
