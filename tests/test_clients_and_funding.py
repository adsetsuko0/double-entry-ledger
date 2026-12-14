from __future__ import annotations

import pytest

from ledger.cli import run_create_client, run_fund
from ledger.domain.errors import AccountNotFound
from ledger.security import API_KEY_PREFIX, generate_api_key, hash_api_key
from ledger.services.clients import create_client
from ledger.services.funding import fund_account
from ledger.services.reconciliation import check_invariants
from tests.service_helpers import (
    Factory,
    balance_of,
    count_rows,
    fetch_rows,
    seed_account,
    seed_client,
    seed_system_account,
)


def test_generated_keys_are_unique_and_prefixed() -> None:
    keys = {generate_api_key() for _ in range(200)}
    assert len(keys) == 200
    assert all(key.startswith(API_KEY_PREFIX) and len(key) >= 40 for key in keys)


def test_hash_is_deterministic_hex() -> None:
    digest = hash_api_key("lk_example")
    assert digest == hash_api_key("lk_example")
    assert len(digest) == 64
    assert digest != hash_api_key("lk_other")


async def test_create_client_stores_only_the_hash(session_factory: Factory) -> None:
    f = session_factory
    async with f() as session:
        client_id, key = await create_client(session, name="  demo  ")

    rows = await fetch_rows(
        f, "SELECT name, api_key_hash FROM api_clients WHERE id = :id", id=client_id
    )
    assert rows == [("demo", hash_api_key(key))]
    assert key not in str(rows[0][1])


@pytest.mark.parametrize("name", ["", "   ", "x" * 101])
async def test_client_name_is_validated(session_factory: Factory, name: str) -> None:
    async with session_factory() as session:
        with pytest.raises(ValueError, match="1-100"):
            await create_client(session, name=name)
    assert await count_rows(session_factory, "SELECT count(*) FROM api_clients") == 0


async def test_fund_account_reuses_one_system_account(session_factory: Factory) -> None:
    f = session_factory
    client = await seed_client(f)
    account = await seed_account(f, client)

    async with f() as session:
        first = await fund_account(session, account_id=account, amount=500)
    async with f() as session:
        await fund_account(session, account_id=account, amount=250)

    assert first.to_balance == 500
    assert await balance_of(f, account) == 750
    assert await count_rows(f, "SELECT count(*) FROM accounts WHERE client_id IS NULL") == 1
    async with f() as session:
        assert await check_invariants(session) == []


async def test_fund_rejects_unknown_and_system_accounts(session_factory: Factory) -> None:
    f = session_factory
    system = await seed_system_account(f)

    async with f() as session:
        with pytest.raises(AccountNotFound):
            await fund_account(session, account_id=999_999, amount=10)
    async with f() as session:
        with pytest.raises(AccountNotFound):
            await fund_account(session, account_id=system, amount=10)


async def test_cli_create_client_prints_the_key_once(
    session_factory: Factory, capsys: pytest.CaptureFixture[str]
) -> None:
    f = session_factory

    assert await run_create_client(f, "demo") == 0

    output = capsys.readouterr().out
    key = next(
        line.split(": ", 1)[1] for line in output.splitlines() if line.startswith("api key: ")
    )
    assert key.startswith(API_KEY_PREFIX)
    sql = "SELECT count(*) FROM api_clients WHERE api_key_hash = :h"
    assert await count_rows(f, sql, h=hash_api_key(key)) == 1


async def test_cli_fund(session_factory: Factory, capsys: pytest.CaptureFixture[str]) -> None:
    f = session_factory
    client = await seed_client(f)
    account = await seed_account(f, client)

    assert await run_fund(f, account, 300) == 0
    assert "balance is now 300" in capsys.readouterr().out
    assert await run_fund(f, 999_999, 300) == 1
    assert "not found" in capsys.readouterr().out
