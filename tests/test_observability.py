from __future__ import annotations

import io
import json
import uuid
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
import structlog
from prometheus_client import REGISTRY
from sqlalchemy.ext.asyncio import create_async_engine

import ledger.api.transfers as transfers_api
from ledger.config import settings
from ledger.context import actor_var
from ledger.db.session import engine as app_engine
from ledger.logging_config import configure_logging
from ledger.main import app
from ledger.metrics import register_pool_metrics
from tests.api_helpers import (
    funded_account,
    make_api_client,
    open_account,
    post_capture,
    post_hold,
    post_reversal,
    post_transfer,
    post_void,
)
from tests.service_helpers import Factory


class LogCapture:
    def __init__(self) -> None:
        self.stream = io.StringIO()

    @property
    def text(self) -> str:
        return self.stream.getvalue()

    def entries(self) -> list[dict[str, Any]]:
        return [json.loads(line) for line in self.text.splitlines() if line.strip()]

    def access(self) -> list[dict[str, Any]]:
        return [entry for entry in self.entries() if entry["event"] == "http_request"]


@pytest.fixture
def logs() -> Iterator[LogCapture]:
    capture = LogCapture()
    configure_logging(level="INFO", json_logs=True, stream=capture.stream)
    try:
        yield capture
    finally:
        configure_logging(level=settings.log_level, json_logs=settings.log_json)


def sample(name: str, **labels: str) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


# ------------------------------------------------------------------------ logs


async def test_the_access_log_line_has_the_request_fields(
    api: httpx.AsyncClient, session_factory: Factory, logs: LogCapture
) -> None:
    client_id, headers = await make_api_client(session_factory)
    account = await open_account(api, headers)

    response = await api.get(f"/v1/accounts/{account}", headers=headers)

    entry = logs.access()[-1]
    assert entry["method"] == "GET"
    assert entry["route"] == "/v1/accounts/{account_id}"
    assert entry["path"] == f"/v1/accounts/{account}"
    assert entry["status"] == 200
    assert entry["client_id"] == client_id
    assert entry["request_id"] == response.headers["x-request-id"]
    assert entry["level"] == "info"
    assert entry["duration_ms"] >= 0
    assert "timestamp" in entry


async def test_a_transfer_logs_its_operation_and_ids(
    api: httpx.AsyncClient, session_factory: Factory, logs: LogCapture
) -> None:
    f = session_factory
    client_id, headers = await make_api_client(f)
    a = await funded_account(api, f, client_id, headers, 1000)
    b = await open_account(api, headers)

    created = await post_transfer(api, headers, "k1", a, b, 300)
    await post_transfer(api, headers, "k1", a, b, 300)

    first, again = logs.access()[-2:]
    assert (first["route"], first["status"], first["operation"]) == (
        "/v1/transfers",
        201,
        "transfer",
    )
    assert first["transfer_id"] == created.json()["transfer_id"]
    assert first["replayed"] is False
    assert (again["replayed"], again["transfer_id"]) == (True, first["transfer_id"])
    assert first["client_id"] == client_id


async def test_rejections_carry_an_error_code(
    api: httpx.AsyncClient, session_factory: Factory, logs: LogCapture
) -> None:
    f = session_factory
    client_id, headers = await make_api_client(f)
    a = await funded_account(api, f, client_id, headers, 100)
    b = await open_account(api, headers)

    await post_transfer(api, headers, "k1", a, b, 500)
    insufficient = logs.access()[-1]
    await api.get("/v1/accounts/1")
    unauthorized = logs.access()[-1]
    await api.post("/v1/accounts", json={"currency": "usd"}, headers=headers)
    invalid = logs.access()[-1]
    await api.get("/nope")
    unknown = logs.access()[-1]

    assert (insufficient["status"], insufficient["error_code"]) == (422, "insufficient_funds")
    assert (unauthorized["status"], unauthorized["error_code"]) == (401, "unauthorized")
    assert "client_id" not in unauthorized
    assert (invalid["status"], invalid["error_code"]) == (422, "validation_error")
    assert (unknown["status"], unknown["error_code"], unknown["route"]) == (
        404,
        "not_found",
        "unmatched",
    )


async def test_the_log_context_does_not_leak_between_requests(
    api: httpx.AsyncClient, session_factory: Factory, logs: LogCapture
) -> None:
    f = session_factory
    client_id, headers = await make_api_client(f)
    a = await funded_account(api, f, client_id, headers, 1000)
    b = await open_account(api, headers)
    await post_transfer(api, headers, "k1", a, b, 100)

    await api.get(f"/v1/accounts/{a}", headers=headers)

    last = logs.access()[-1]
    assert last["route"] == "/v1/accounts/{account_id}"
    assert "transfer_id" not in last
    assert "operation" not in last


async def test_health_and_metrics_are_not_in_the_access_log(
    api: httpx.AsyncClient, logs: LogCapture
) -> None:
    await api.get("/health")
    await api.get("/metrics")

    assert logs.access() == []


async def test_secrets_are_not_logged(
    api: httpx.AsyncClient, session_factory: Factory, logs: LogCapture
) -> None:
    f = session_factory
    client_id, headers = await make_api_client(f)
    a = await funded_account(api, f, client_id, headers, 1000)
    b = await open_account(api, headers)
    api_key = headers["Authorization"].removeprefix("Bearer ")

    await post_transfer(api, headers, "k1", a, b, 100)
    await api.get("/v1/accounts", headers={"Authorization": "Bearer lk_wrong_secret_value"})

    assert logs.access()
    assert api_key not in logs.text
    assert "lk_wrong_secret_value" not in logs.text
    assert "authorization" not in logs.text.lower()


async def test_the_actor_is_logged_when_it_is_not_a_regular_client(
    api: httpx.AsyncClient, session_factory: Factory, logs: LogCapture
) -> None:
    _, headers = await make_api_client(session_factory)
    account = await open_account(api, headers)
    token = actor_var.set("agent")
    try:
        await api.get(f"/v1/accounts/{account}", headers=headers)
    finally:
        actor_var.reset(token)

    assert logs.access()[-1]["actor"] == "agent"
    assert "actor" not in logs.access()[0]


async def test_unexpected_errors_are_logged_with_the_traceback_but_not_returned(
    api: httpx.AsyncClient,
    session_factory: Factory,
    logs: LogCapture,
    monkeypatch: pytest.MonkeyPatch,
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
    assert "secret internal detail" not in response.text
    errors = [e for e in logs.entries() if e["event"] == "unhandled_exception"]
    assert len(errors) == 1
    assert errors[0]["level"] == "error"
    assert "secret internal detail" in errors[0]["exception"]
    assert errors[0]["route"] == "/v1/transfers"
    assert "request_id" in errors[0]
    last = logs.access()[-1]
    assert (last["status"], last["level"], last["error_code"]) == (500, "error", "internal_error")


def test_the_log_level_filters_lines_and_the_console_mode_works() -> None:
    capture = LogCapture()
    try:
        configure_logging(level="WARNING", json_logs=True, stream=capture.stream)
        structlog.get_logger().info("quiet_event")
        structlog.get_logger().warning("loud_event", detail=1)
        assert [e["event"] for e in capture.entries()] == ["loud_event"]

        console = LogCapture()
        configure_logging(level="INFO", json_logs=False, stream=console.stream)
        structlog.get_logger().info("readable_event")
        assert "readable_event" in console.text
    finally:
        configure_logging(level=settings.log_level, json_logs=settings.log_json)


# --------------------------------------------------------------------- metrics


async def test_http_metrics_use_route_templates_and_status_codes(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    _, headers = await make_api_client(session_factory)
    account = await open_account(api, headers)
    route = "/v1/accounts/{account_id}"
    requests_before = sample("ledger_http_requests_total", method="GET", route=route, status="200")
    durations_before = sample(
        "ledger_http_request_duration_seconds_count", method="GET", route=route
    )

    await api.get(f"/v1/accounts/{account}", headers=headers)
    await api.get(f"/v1/accounts/{account}", headers=headers)

    after = sample("ledger_http_requests_total", method="GET", route=route, status="200")
    assert after - requests_before == 2
    count = sample("ledger_http_request_duration_seconds_count", method="GET", route=route)
    assert count - durations_before == 2
    assert sample("ledger_http_request_duration_seconds_sum", method="GET", route=route) > 0


async def test_unknown_paths_do_not_create_new_label_values(api: httpx.AsyncClient) -> None:
    for _ in range(5):
        await api.get(f"/random/path/{uuid.uuid4().hex}")

    routes = {
        sample_.labels["route"]
        for metric in REGISTRY.collect()
        if metric.name.startswith("ledger_http_request")
        for sample_ in metric.samples
        if "route" in sample_.labels
    }
    assert "unmatched" in routes
    assert not any("random" in route for route in routes)


async def test_the_in_progress_gauge_returns_to_its_value(api: httpx.AsyncClient) -> None:
    before = sample("ledger_http_requests_in_progress")

    await api.get("/health")

    assert sample("ledger_http_requests_in_progress") == before


async def test_money_operations_are_counted_by_operation_and_replay(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    f = session_factory
    client_id, headers = await make_api_client(f)
    a = await funded_account(api, f, client_id, headers, 1000)
    b = await open_account(api, headers)
    keys = [
        (operation, replayed)
        for operation in ("transfer", "reversal", "hold", "capture", "void")
        for replayed in ("true", "false")
    ]

    def counts() -> dict[tuple[str, str], float]:
        return {
            (op, replayed): sample("ledger_operations_total", operation=op, replayed=replayed)
            for op, replayed in keys
        }

    before = counts()
    original = (await post_transfer(api, headers, "t1", a, b, 100)).json()["transfer_id"]
    await post_transfer(api, headers, "t1", a, b, 100)
    await post_reversal(api, headers, "r1", original)
    first = (await post_hold(api, headers, "h1", a, b, 50)).json()["hold_id"]
    await post_capture(api, headers, "c1", first)
    second = (await post_hold(api, headers, "h2", a, b, 50)).json()["hold_id"]
    await post_void(api, headers, "v1", second)
    await post_void(api, headers, "v1", second)

    after = counts()
    gained = {key: after[key] - before[key] for key in keys if after[key] != before[key]}
    assert gained == {
        ("transfer", "false"): 1,
        ("transfer", "true"): 1,
        ("reversal", "false"): 1,
        ("hold", "false"): 2,
        ("capture", "false"): 1,
        ("void", "false"): 1,
        ("void", "true"): 1,
    }


async def test_rejections_are_counted_by_code(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    f = session_factory
    client_id, headers = await make_api_client(f)
    a = await funded_account(api, f, client_id, headers, 100)
    b = await open_account(api, headers)
    codes = (
        "insufficient_funds",
        "unauthorized",
        "validation_error",
        "not_found",
        "account_not_found",
    )
    before = {code: sample("ledger_rejected_requests_total", code=code) for code in codes}

    await post_transfer(api, headers, "k1", a, b, 500)
    await api.get("/v1/accounts/1")
    await api.post("/v1/accounts", json={"currency": "usd"}, headers=headers)
    await api.get("/nope")
    await post_transfer(api, headers, "k2", a, 999_999, 1)

    after = {code: sample("ledger_rejected_requests_total", code=code) for code in codes}
    assert {code: after[code] - before[code] for code in codes} == {code: 1 for code in codes}


async def test_lock_wait_is_observed_when_account_rows_are_locked(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    f = session_factory
    client_id, headers = await make_api_client(f)
    a = await funded_account(api, f, client_id, headers, 1000)
    b = await open_account(api, headers)
    operations = ("transfer", "reversal", "hold", "capture", "void")

    def waits() -> dict[str, float]:
        return {op: sample("ledger_lock_wait_seconds_count", operation=op) for op in operations}

    before = waits()
    original = (await post_transfer(api, headers, "t1", a, b, 100)).json()["transfer_id"]
    await post_transfer(api, headers, "t1", a, b, 100)  # a replay locks nothing
    await post_reversal(api, headers, "r1", original)
    first = (await post_hold(api, headers, "h1", a, b, 50)).json()["hold_id"]
    await post_capture(api, headers, "c1", first)
    second = (await post_hold(api, headers, "h2", a, b, 50)).json()["hold_id"]
    await post_void(api, headers, "v1", second)  # a void locks no account rows

    after = waits()
    assert {op: after[op] - before[op] for op in operations} == {
        "transfer": 1,
        "reversal": 1,
        "hold": 2,
        "capture": 1,
        "void": 0,
    }


async def test_the_metrics_endpoint_exposes_the_metrics(api: httpx.AsyncClient) -> None:
    await api.get("/health")

    response = await api.get("/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    for name in (
        "ledger_http_requests_total",
        "ledger_http_request_duration_seconds_bucket",
        "ledger_http_requests_in_progress",
        "ledger_db_pool_checked_out",
        "ledger_db_pool_idle",
        "ledger_db_pool_capacity",
    ):
        assert name in response.text


def test_the_metrics_endpoint_is_not_in_the_openapi_schema() -> None:
    assert "/metrics" not in app.openapi()["paths"]


async def test_the_metrics_token_protects_the_endpoint(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "metrics_token", "s3cret-token")

    missing = await api.get("/metrics")
    wrong = await api.get("/metrics", headers={"Authorization": "Bearer wrong"})
    scheme = await api.get("/metrics", headers={"Authorization": "Basic s3cret-token"})
    allowed = await api.get("/metrics", headers={"Authorization": "Bearer s3cret-token"})

    assert [missing.status_code, wrong.status_code, scheme.status_code] == [401, 401, 401]
    assert missing.json()["error"]["code"] == "unauthorized"
    assert allowed.status_code == 200
    assert "s3cret-token" not in allowed.text


async def test_the_pool_gauges_follow_the_pool(database_url: str) -> None:
    engine = create_async_engine(database_url, pool_size=3, max_overflow=2)
    register_pool_metrics(engine.sync_engine.pool, capacity=5)
    try:
        assert sample("ledger_db_pool_capacity") == 5
        assert sample("ledger_db_pool_checked_out") == 0
        first = await engine.connect()
        second = await engine.connect()
        try:
            assert sample("ledger_db_pool_checked_out") == 2
        finally:
            await first.close()
            await second.close()
        assert sample("ledger_db_pool_checked_out") == 0
        assert sample("ledger_db_pool_idle") == 2
    finally:
        await engine.dispose()
        register_pool_metrics(
            app_engine.sync_engine.pool,
            capacity=settings.db_pool_size + settings.db_max_overflow,
        )
