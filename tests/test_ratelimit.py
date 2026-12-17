from __future__ import annotations

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from prometheus_client import REGISTRY

from ledger.api import deps
from ledger.ratelimit import TokenBucketLimiter, build_limiter
from tests.api_helpers import funded_account, make_api_client, open_account, post_transfer
from tests.service_helpers import Factory, balance_of, count_rows


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def rejected(code: str) -> float:
    return REGISTRY.get_sample_value("ledger_rejected_requests_total", {"code": code}) or 0.0


# ------------------------------------------------------------------- the bucket


def test_a_burst_is_allowed_and_then_requests_are_denied() -> None:
    limiter = TokenBucketLimiter(rate=1.0, burst=3, clock=Clock())

    decisions = [limiter.check(7) for _ in range(5)]

    assert [d.allowed for d in decisions] == [True, True, True, False, False]
    assert decisions[3].retry_after == pytest.approx(1.0)


def test_tokens_come_back_at_the_configured_rate() -> None:
    clock = Clock()
    limiter = TokenBucketLimiter(rate=2.0, burst=2, clock=clock)
    for _ in range(2):
        assert limiter.check(1).allowed
    assert not limiter.check(1).allowed

    clock.now += 0.25
    half = limiter.check(1)
    clock.now += 0.25
    full = limiter.check(1)

    assert (half.allowed, half.retry_after) == (False, pytest.approx(0.25))
    assert full.allowed


def test_idle_time_never_stores_more_than_the_burst() -> None:
    clock = Clock()
    limiter = TokenBucketLimiter(rate=5.0, burst=3, clock=clock)

    # Создаём bucket: после запроса остаётся 2 токена.
    assert limiter.check(1).allowed

    # Имитируем длительный простой.
    clock.now += 1_000_000

    # После пополнения должно быть максимум 3 токена.
    decisions = [limiter.check(1).allowed for _ in range(4)]

    assert decisions == [True, True, True, False]


def test_every_key_has_its_own_bucket() -> None:
    limiter = TokenBucketLimiter(rate=0.001, burst=1, clock=Clock())

    assert limiter.check(1).allowed
    assert not limiter.check(1).allowed
    assert limiter.check(2).allowed


@pytest.mark.parametrize(("rate", "burst"), [(0, 1), (-1, 1), (1, 0), (1, -3)])
def test_invalid_parameters_are_rejected(rate: float, burst: int) -> None:
    with pytest.raises(ValueError, match="positive"):
        TokenBucketLimiter(rate, burst)


def test_the_limiter_is_only_built_when_enabled() -> None:
    assert build_limiter(False, 10, 10) is None
    limiter = build_limiter(True, 10, 20)
    assert limiter is not None
    assert (limiter.rate, limiter.burst) == (10, 20)


@settings(max_examples=200, deadline=None)
@given(
    rate=st.floats(min_value=0.1, max_value=100, allow_nan=False),
    burst=st.integers(min_value=1, max_value=50),
    gaps=st.lists(st.floats(min_value=0, max_value=5, allow_nan=False), min_size=1, max_size=200),
)
def test_never_more_than_burst_plus_rate_times_elapsed(
    rate: float, burst: int, gaps: list[float]
) -> None:
    clock = Clock()
    limiter = TokenBucketLimiter(rate, burst, clock)
    start = clock.now
    allowed = 0
    for gap in gaps:
        clock.now += gap
        allowed += limiter.check(1).allowed

    assert allowed <= burst + rate * (clock.now - start) + 1e-6


# -------------------------------------------------------------------------- API


async def test_requests_over_the_limit_get_429_with_retry_after(
    api: httpx.AsyncClient, session_factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, headers = await make_api_client(session_factory)
    clock = Clock()
    monkeypatch.setattr(deps, "limiter", TokenBucketLimiter(1.0, 3, clock))
    before = rejected("rate_limited")

    responses = [await api.get("/v1/accounts", headers=headers) for _ in range(5)]

    assert [r.status_code for r in responses] == [200, 200, 200, 429, 429]
    limited = responses[3]
    assert limited.json()["error"]["code"] == "rate_limited"
    assert limited.headers["retry-after"] == "1"
    assert rejected("rate_limited") - before == 2
    clock.now += 1.0
    assert (await api.get("/v1/accounts", headers=headers)).status_code == 200


async def test_one_client_cannot_use_up_the_budget_of_another(
    api: httpx.AsyncClient, session_factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, noisy = await make_api_client(session_factory, "noisy")
    _, quiet = await make_api_client(session_factory, "quiet")
    monkeypatch.setattr(deps, "limiter", TokenBucketLimiter(0.001, 2, Clock()))

    noisy_codes = [(await api.get("/v1/accounts", headers=noisy)).status_code for _ in range(4)]
    quiet_codes = [(await api.get("/v1/accounts", headers=quiet)).status_code for _ in range(2)]

    assert noisy_codes == [200, 200, 429, 429]
    assert quiet_codes == [200, 200]


async def test_a_limited_transfer_is_not_executed(
    api: httpx.AsyncClient, session_factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = session_factory
    client_id, headers = await make_api_client(f)
    a = await funded_account(api, f, client_id, headers, 1000)
    b = await open_account(api, headers)
    monkeypatch.setattr(deps, "limiter", TokenBucketLimiter(0.001, 1, Clock()))

    first = await post_transfer(api, headers, "k1", a, b, 100)
    second = await post_transfer(api, headers, "k2", a, b, 100)

    assert (first.status_code, second.status_code) == (201, 429)
    assert await balance_of(f, a) == 900
    sql = "SELECT count(*) FROM {} WHERE {} = 'k2'"
    assert await count_rows(f, sql.format("transfers", "idempotency_key")) == 0
    assert await count_rows(f, sql.format("idempotency_keys", "key")) == 0


@pytest.mark.parametrize(
    ("method", "url", "body"),
    [
        ("GET", "/v1/accounts", None),
        ("GET", "/v1/accounts/1/entries", None),
        ("GET", "/v1/transfers/1", None),
        ("POST", "/v1/accounts", {"currency": "usd"}),
        ("POST", "/v1/holds", {"source_account_id": 1}),
        ("POST", "/v1/transfers/1/reversal", None),
    ],
)
async def test_every_v1_request_costs_a_token_even_when_it_fails(
    api: httpx.AsyncClient,
    session_factory: Factory,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    url: str,
    body: dict[str, object] | None,
) -> None:
    _, headers = await make_api_client(session_factory)
    monkeypatch.setattr(deps, "limiter", TokenBucketLimiter(0.001, 1, Clock()))
    request_headers = {**headers, "Idempotency-Key": "k"}

    first = await api.request(method, url, json=body, headers=request_headers)
    second = await api.request(method, url, json=body, headers=request_headers)

    assert first.status_code != 429
    assert second.status_code == 429


async def test_health_metrics_and_unauthenticated_requests_are_not_limited(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Known limitation, documented in ADR 0017: a flood of requests with bad keys is not
    # limited here; each of them costs one lookup in the database.
    monkeypatch.setattr(deps, "limiter", TokenBucketLimiter(0.001, 1, Clock()))

    codes = [
        (await api.get("/health")).status_code,
        (await api.get("/metrics")).status_code,
        *[(await api.get("/v1/accounts")).status_code for _ in range(3)],
    ]

    assert codes == [200, 200, 401, 401, 401]
