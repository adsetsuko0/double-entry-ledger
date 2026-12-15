"""Broken Object Level Authorization: a client must not reach another client's objects.

Every attack is run twice by the attacker (client B): once against real objects of
client A and once against ids that do not exist. Both runs must give the same answer,
so ids cannot be probed, and nothing in the database may change.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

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
    post_reversal,
    post_transfer,
    post_void,
)
from tests.service_helpers import Factory, count_rows, fetch_rows, fund, seed_system_account

MISSING = 999_999_000
COUNT_QUERIES = (
    "SELECT count(*) FROM transfers",
    "SELECT count(*) FROM entries",
    "SELECT count(*) FROM audit_log",
    "SELECT count(*) FROM idempotency_keys",
    "SELECT count(*) FROM holds",
)


@dataclass(frozen=True)
class Ids:
    account: int  # an account of client A
    other_account: int  # another account of client A
    own_account: int  # an account of the attacker (client B)
    system_account: int
    transfer: int  # a transfer of client A
    hold: int  # an active hold of client A


@dataclass(frozen=True)
class World:
    a_headers: Headers
    b_headers: Headers
    real: Ids
    missing: Ids


Attack = Callable[[httpx.AsyncClient, Headers, Ids], Awaitable[httpx.Response]]


def key() -> str:
    return uuid.uuid4().hex


async def read_account(api: httpx.AsyncClient, headers: Headers, ids: Ids) -> httpx.Response:
    return await api.get(f"/v1/accounts/{ids.account}", headers=headers)


async def read_statement(api: httpx.AsyncClient, headers: Headers, ids: Ids) -> httpx.Response:
    return await get_statement(api, headers, ids.account)


async def steal_from_account(api: httpx.AsyncClient, headers: Headers, ids: Ids) -> httpx.Response:
    return await post_transfer(api, headers, key(), ids.account, ids.own_account, 100)


async def push_into_account(api: httpx.AsyncClient, headers: Headers, ids: Ids) -> httpx.Response:
    return await post_transfer(api, headers, key(), ids.own_account, ids.account, 100)


async def move_between_foreign_accounts(
    api: httpx.AsyncClient, headers: Headers, ids: Ids
) -> httpx.Response:
    return await post_transfer(api, headers, key(), ids.account, ids.other_account, 100)


async def draw_from_system_account(
    api: httpx.AsyncClient, headers: Headers, ids: Ids
) -> httpx.Response:
    return await post_transfer(api, headers, key(), ids.system_account, ids.own_account, 100)


async def read_transfer(api: httpx.AsyncClient, headers: Headers, ids: Ids) -> httpx.Response:
    return await api.get(f"/v1/transfers/{ids.transfer}", headers=headers)


async def reverse_foreign_transfer(
    api: httpx.AsyncClient, headers: Headers, ids: Ids
) -> httpx.Response:
    return await post_reversal(api, headers, key(), ids.transfer)


async def hold_foreign_money(api: httpx.AsyncClient, headers: Headers, ids: Ids) -> httpx.Response:
    return await post_hold(api, headers, key(), ids.account, ids.own_account, 10)


async def hold_into_foreign_account(
    api: httpx.AsyncClient, headers: Headers, ids: Ids
) -> httpx.Response:
    return await post_hold(api, headers, key(), ids.own_account, ids.account, 10)


async def capture_foreign_hold(
    api: httpx.AsyncClient, headers: Headers, ids: Ids
) -> httpx.Response:
    return await post_capture(api, headers, key(), ids.hold)


async def void_foreign_hold(api: httpx.AsyncClient, headers: Headers, ids: Ids) -> httpx.Response:
    return await post_void(api, headers, key(), ids.hold)


async def read_foreign_hold(api: httpx.AsyncClient, headers: Headers, ids: Ids) -> httpx.Response:
    return await api.get(f"/v1/holds/{ids.hold}", headers=headers)


ATTACKS: list[tuple[Attack, str]] = [
    (read_account, "account_not_found"),
    (read_statement, "account_not_found"),
    (steal_from_account, "account_not_found"),
    (push_into_account, "account_not_found"),
    (move_between_foreign_accounts, "account_not_found"),
    (draw_from_system_account, "account_not_found"),
    (read_transfer, "transfer_not_found"),
    (reverse_foreign_transfer, "transfer_not_found"),
    (hold_foreign_money, "account_not_found"),
    (hold_into_foreign_account, "account_not_found"),
    (capture_foreign_hold, "hold_not_found"),
    (void_foreign_hold, "hold_not_found"),
    (read_foreign_hold, "hold_not_found"),
]


async def build_world(api: httpx.AsyncClient, f: Factory) -> World:
    a_client, a_headers = await make_api_client(f, "client-a")
    b_client, b_headers = await make_api_client(f, "client-b")
    a1 = await funded_account(api, f, a_client, a_headers, 1000)
    a2 = await open_account(api, a_headers)
    transfer_id = (await post_transfer(api, a_headers, key(), a1, a2, 100)).json()["transfer_id"]
    hold_id = (await post_hold(api, a_headers, key(), a1, a2, 50)).json()["hold_id"]
    b1 = await open_account(api, b_headers)
    system = await seed_system_account(f)
    await fund(f, b_client, system, b1, 1000)
    return World(
        a_headers=a_headers,
        b_headers=b_headers,
        real=Ids(a1, a2, b1, system, transfer_id, hold_id),
        missing=Ids(MISSING, MISSING + 1, b1, MISSING + 2, MISSING + 3, MISSING + 4),
    )


async def snapshot(f: Factory) -> tuple[object, ...]:
    accounts = await fetch_rows(f, "SELECT id, balance, held FROM accounts ORDER BY id")
    holds = await fetch_rows(f, "SELECT id, status FROM holds ORDER BY id")
    counts = [await count_rows(f, query) for query in COUNT_QUERIES]
    return (accounts, holds, counts)


@pytest.mark.parametrize(
    ("attack", "code"), ATTACKS, ids=[attack.__name__ for attack, _ in ATTACKS]
)
async def test_foreign_objects_are_indistinguishable_from_missing_ones(
    api: httpx.AsyncClient, session_factory: Factory, attack: Attack, code: str
) -> None:
    world = await build_world(api, session_factory)
    before = await snapshot(session_factory)

    foreign = await attack(api, world.b_headers, world.real)
    missing = await attack(api, world.b_headers, world.missing)

    assert (foreign.status_code, foreign.json()["error"]["code"]) == (404, code)
    assert (missing.status_code, missing.json()["error"]["code"]) == (404, code)
    assert await snapshot(session_factory) == before


OWNER_ATTACKS = [pair for pair in ATTACKS if pair[0] is not draw_from_system_account]


@pytest.mark.parametrize(
    "attack", [attack for attack, _ in OWNER_ATTACKS], ids=[a.__name__ for a, _ in OWNER_ATTACKS]
)
async def test_the_same_operations_work_for_the_owner(
    api: httpx.AsyncClient, session_factory: Factory, attack: Attack
) -> None:
    """Control: the attacks are realistic, they fail for B only because of ownership."""
    world = await build_world(api, session_factory)
    ids = Ids(
        account=world.real.account,
        other_account=world.real.other_account,
        own_account=world.real.other_account,
        system_account=world.real.system_account,
        transfer=world.real.transfer,
        hold=world.real.hold,
    )

    response = await attack(api, world.a_headers, ids)

    assert response.status_code in (200, 201), response.text


async def test_a_client_cannot_use_the_system_account_even_for_itself(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    world = await build_world(api, session_factory)

    response = await draw_from_system_account(api, world.a_headers, world.real)

    assert (response.status_code, response.json()["error"]["code"]) == (404, "account_not_found")
