"""The number of SQL statements per request is part of the design: every statement is a
round trip to the database and work for SQLAlchemy. Change EXPECTED together with the
code and record the change in docs/benchmarks.md (section 39)."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

import httpx
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.api_helpers import funded_account, make_api_client, open_account, post_transfer
from tests.service_helpers import (
    Factory,
    do_transfer,
    fund,
    seed_account,
    seed_client,
    seed_system_account,
)

# Counts derived from reading the code at the start of day 18; the first run confirms them.
EXPECTED = {
    "transfer": 6,
    "replay": 2,
    "api_transfer": 8,
    "api_replay": 4,
}


@contextmanager
def capture_statements(factory: Factory) -> Generator[list[str], None, None]:
    bind: AsyncEngine = factory.kw["bind"]
    engine = bind.sync_engine
    statements: list[str] = []

    def on_execute(
        conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, executemany: bool
    ) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", on_execute)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", on_execute)


def describe(statements: list[str]) -> str:
    return "\n".join(f"{i + 1:2}. {' '.join(s.split())[:90]}" for i, s in enumerate(statements))


async def test_statements_per_service_transfer_and_replay(session_factory: Factory) -> None:
    f = session_factory
    client = await seed_client(f)
    system = await seed_system_account(f)
    source = await seed_account(f, client)
    target = await seed_account(f, client)
    await fund(f, client, system, source, 1000)

    with capture_statements(f) as first:
        await do_transfer(f, client, "t1", source, target, 100)
    with capture_statements(f) as replay:
        await do_transfer(f, client, "t1", source, target, 100)

    assert len(first) == EXPECTED["transfer"], describe(first)
    assert len(replay) == EXPECTED["replay"], describe(replay)


async def test_statements_per_api_transfer_and_replay(
    api: httpx.AsyncClient, session_factory: Factory
) -> None:
    f = session_factory
    client_id, headers = await make_api_client(f)
    a = await funded_account(api, f, client_id, headers, 1000)
    b = await open_account(api, headers)

    with capture_statements(f) as first:
        assert (await post_transfer(api, headers, "k1", a, b, 100)).status_code == 201
    with capture_statements(f) as replay:
        assert (await post_transfer(api, headers, "k1", a, b, 100)).status_code == 201

    # The API adds two lookups: the API key and the ownership of both accounts.
    assert len(first) == EXPECTED["api_transfer"], describe(first)
    assert len(replay) == EXPECTED["api_replay"], describe(replay)
