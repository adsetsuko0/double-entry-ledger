from __future__ import annotations

import json

import asyncpg
import pytest
from sqlalchemy import text

from ledger.context import actor_var, request_id_var
from ledger.domain.errors import InsufficientFunds
from ledger.services import transfers as transfers_module
from ledger.services.reconciliation import reconcile
from ledger.services.reversals import reverse_transfer
from ledger.services.transfers import transfer
from tests.helpers import Conn, make_client, make_transfer
from tests.service_helpers import (
    Factory,
    balance_of,
    fund,
    run_parallel,
    seed_account,
    seed_client,
    seed_system_account,
    transfer_job,
)


async def fetch(factory: Factory, sql: str, **params: object) -> list[tuple[object, ...]]:
    async with factory() as session:
        rows = (await session.execute(text(sql), params)).all()
    return [tuple(row) for row in rows]


async def setup(factory: Factory, funds: int) -> tuple[int, int, int]:
    client = await seed_client(factory)
    system = await seed_system_account(factory)
    source = await seed_account(factory, client)
    target = await seed_account(factory, client)
    await fund(factory, client, system, source, funds)
    return client, source, target


async def do_transfer(
    factory: Factory, client: int, key: str, src: int, dst: int, amount: int
) -> int:
    async with factory() as session:
        result = await transfer(
            session,
            client_id=client,
            idempotency_key=key,
            from_account_id=src,
            to_account_id=dst,
            amount=amount,
        )
    return result.transfer_id


async def test_transfer_writes_one_audit_row(session_factory: Factory) -> None:
    f = session_factory
    client, source, target = await setup(f, 1000)

    transfer_id = await do_transfer(f, client, "t1", source, target, 300)

    rows = await fetch(
        f,
        "SELECT client_id, action, transfer_id, request_id, actor, details::text "
        "FROM audit_log WHERE idempotency_key = :k",
        k="t1",
    )
    assert len(rows) == 1
    client_id, action, audited_transfer, request_id, actor, details = rows[0]
    assert (client_id, action, audited_transfer, request_id, actor) == (
        client,
        "transfer",
        transfer_id,
        None,
        "api",
    )
    assert json.loads(str(details)) == {
        "from_account_id": source,
        "to_account_id": target,
        "amount": 300,
    }


async def test_request_id_and_actor_come_from_the_context(session_factory: Factory) -> None:
    f = session_factory
    client, source, target = await setup(f, 1000)

    request_token = request_id_var.set("req-42")
    actor_token = actor_var.set("agent")
    try:
        await do_transfer(f, client, "t1", source, target, 100)
    finally:
        request_id_var.reset(request_token)
        actor_var.reset(actor_token)

    rows = await fetch(
        f, "SELECT request_id, actor FROM audit_log WHERE idempotency_key = :k", k="t1"
    )
    assert rows == [("req-42", "agent")]


async def test_reversal_is_audited(session_factory: Factory) -> None:
    f = session_factory
    client, source, target = await setup(f, 1000)
    original = await do_transfer(f, client, "t1", source, target, 300)

    async with f() as session:
        reversal = await reverse_transfer(
            session, client_id=client, idempotency_key="r1", transfer_id=original
        )

    rows = await fetch(
        f,
        "SELECT action, transfer_id, details::text FROM audit_log WHERE idempotency_key = :k",
        k="r1",
    )
    assert len(rows) == 1
    assert (rows[0][0], rows[0][1]) == ("reversal", reversal.transfer_id)
    assert json.loads(str(rows[0][2])) == {"reverses_transfer_id": original}


async def test_replay_does_not_write_a_second_audit_row(session_factory: Factory) -> None:
    f = session_factory
    client, source, target = await setup(f, 1000)

    await do_transfer(f, client, "t1", source, target, 300)
    await do_transfer(f, client, "t1", source, target, 300)

    rows = await fetch(f, "SELECT count(*) FROM audit_log WHERE idempotency_key = :k", k="t1")
    assert rows == [(1,)]


async def test_rejected_operation_leaves_no_audit_row(session_factory: Factory) -> None:
    f = session_factory
    client, source, target = await setup(f, 100)

    with pytest.raises(InsufficientFunds):
        await do_transfer(f, client, "t1", source, target, 500)

    rows = await fetch(f, "SELECT count(*) FROM audit_log WHERE idempotency_key = :k", k="t1")
    assert rows == [(0,)]


async def test_audit_failure_rolls_the_operation_back(
    session_factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = session_factory
    client, source, target = await setup(f, 1000)

    async def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("simulated audit failure")

    monkeypatch.setattr(transfers_module, "record_audit", boom)
    with pytest.raises(RuntimeError):
        await do_transfer(f, client, "t1", source, target, 300)
    monkeypatch.undo()

    assert await balance_of(f, source) == 1000
    rows = await fetch(f, "SELECT count(*) FROM transfers WHERE idempotency_key = :k", k="t1")
    assert rows == [(0,)]


# ---------------------------------------------------------------- database level


async def make_audit(
    conn: Conn,
    client_id: int,
    transfer_id: int,
    *,
    action: str = "transfer",
    actor: str = "api",
) -> int:
    return int(
        await conn.fetchval(
            "INSERT INTO audit_log (client_id, action, transfer_id, idempotency_key, actor) "
            "VALUES ($1, $2, $3, 'k1', $4) RETURNING id",
            client_id,
            action,
            transfer_id,
            actor,
        )
    )


@pytest.mark.parametrize(
    "sql",
    ["UPDATE audit_log SET actor = 'agent'", "DELETE FROM audit_log", "TRUNCATE audit_log"],
)
async def test_audit_rows_are_immutable(conn: Conn, sql: str) -> None:
    client = await make_client(conn)
    transfer_id = await make_transfer(conn, client, key="k1")
    await make_audit(conn, client, transfer_id)

    with pytest.raises(asyncpg.RestrictViolationError):
        await conn.execute(sql)


async def test_one_audit_row_per_transfer(conn: Conn) -> None:
    client = await make_client(conn)
    transfer_id = await make_transfer(conn, client, key="k1")
    await make_audit(conn, client, transfer_id)

    with pytest.raises(asyncpg.UniqueViolationError):
        await make_audit(conn, client, transfer_id)


@pytest.mark.parametrize(("action", "actor"), [("payout", "api"), ("transfer", "robot")])
async def test_audit_action_and_actor_are_validated(conn: Conn, action: str, actor: str) -> None:
    client = await make_client(conn)
    transfer_id = await make_transfer(conn, client, key="k1")

    with pytest.raises(asyncpg.CheckViolationError):
        await make_audit(conn, client, transfer_id, action=action, actor=actor)


@pytest.mark.concurrency
async def test_parallel_transfers_are_all_audited(concurrent_factory: Factory) -> None:
    f = concurrent_factory
    client = await seed_client(f)
    system = await seed_system_account(f)
    receiver = await seed_account(f, client)
    senders = [await seed_account(f, client) for _ in range(50)]
    for sender in senders:
        await fund(f, client, system, sender, 100)

    await run_parallel(
        f, [transfer_job(client, f"k{i}", s, receiver, 100) for i, s in enumerate(senders)]
    )

    unaudited = await fetch(
        f,
        "SELECT count(*) FROM transfers t LEFT JOIN audit_log a ON a.transfer_id = t.id "
        "WHERE a.id IS NULL",
    )
    assert unaudited == [(0,)]
    async with f() as session:
        report = await reconcile(session)
    assert report.ok
