from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import text

from ledger.domain.errors import (
    AlreadyReversed,
    IdempotencyKeyReused,
    InsufficientFunds,
    TransferNotFound,
    TransferNotReversible,
)
from ledger.services import reversals as reversals_module
from ledger.services.reconciliation import check_invariants
from ledger.services.reversals import reverse_transfer
from ledger.services.transfers import TransferResult, transfer
from tests.service_helpers import (
    Factory,
    balance_of,
    fund,
    reverse_job,
    run_parallel,
    seed_account,
    seed_client,
    seed_system_account,
    summary,
    transfer_job,
)


async def fetch(factory: Factory, sql: str, **params: object) -> list[tuple[Any, ...]]:
    async with factory() as session:
        rows = (await session.execute(text(sql), params)).all()
    return [tuple(row) for row in rows]


async def count(factory: Factory, sql: str, **params: object) -> int:
    rows = await fetch(factory, sql, **params)
    return int(rows[0][0])


async def do_transfer(
    factory: Factory, client_id: int, key: str, src: int, dst: int, amount: int
) -> TransferResult:
    async with factory() as session:
        return await transfer(
            session,
            client_id=client_id,
            idempotency_key=key,
            from_account_id=src,
            to_account_id=dst,
            amount=amount,
        )


async def do_reverse(
    factory: Factory, client_id: int, key: str, transfer_id: int
) -> TransferResult:
    async with factory() as session:
        return await reverse_transfer(
            session, client_id=client_id, idempotency_key=key, transfer_id=transfer_id
        )


async def setup(factory: Factory, funds: int) -> tuple[int, int, int, int]:
    """Return (client, system account, funded source, empty target)."""
    client = await seed_client(factory)
    system = await seed_system_account(factory)
    source = await seed_account(factory, client)
    target = await seed_account(factory, client)
    await fund(factory, client, system, source, funds)
    return client, system, source, target


async def seed_other_client(factory: Factory) -> int:
    async with factory() as session:
        value = (
            await session.execute(
                text(
                    "INSERT INTO api_clients (name, api_key_hash) "
                    "VALUES ('other', 'other-hash') RETURNING id"
                )
            )
        ).scalar_one()
        await session.commit()
    return int(value)


async def test_reversal_mirrors_entries_and_restores_balances(
    session_factory: Factory,
) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)
    original = await do_transfer(f, client, "t1", source, target, 300)

    reversal = await do_reverse(f, client, "r1", original.transfer_id)

    assert reversal.replayed is False
    assert reversal.transfer_id != original.transfer_id
    assert (reversal.from_balance, reversal.to_balance) == (0, 1000)
    assert await balance_of(f, source) == 1000
    assert await balance_of(f, target) == 0

    rows = await fetch(
        f,
        "SELECT kind, reverses_transfer_id FROM transfers WHERE id = :id",
        id=reversal.transfer_id,
    )
    assert rows == [("reversal", original.transfer_id)]

    mirrored = await fetch(
        f,
        "SELECT account_id, amount, balance_after FROM entries "
        "WHERE transfer_id = :t ORDER BY account_id",
        t=reversal.transfer_id,
    )
    assert mirrored == [(source, 300, 1000), (target, -300, 0)]

    untouched = await fetch(
        f,
        "SELECT account_id, amount, balance_after FROM entries "
        "WHERE transfer_id = :t ORDER BY account_id",
        t=original.transfer_id,
    )
    assert untouched == [(source, -300, 700), (target, 300, 300)]

    async with f() as session:
        assert await check_invariants(session) == []


async def test_reversing_twice_with_different_keys_is_rejected(
    session_factory: Factory,
) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)
    original = await do_transfer(f, client, "t1", source, target, 300)
    await do_reverse(f, client, "r1", original.transfer_id)

    with pytest.raises(AlreadyReversed):
        await do_reverse(f, client, "r2", original.transfer_id)

    sql = "SELECT count(*) FROM transfers WHERE reverses_transfer_id = :t"
    assert await count(f, sql, t=original.transfer_id) == 1
    assert await count(f, "SELECT count(*) FROM idempotency_keys WHERE key = 'r2'") == 0
    assert await balance_of(f, source) == 1000


async def test_replay_of_a_reversal(session_factory: Factory) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)
    original = await do_transfer(f, client, "t1", source, target, 300)

    first = await do_reverse(f, client, "r1", original.transfer_id)
    second = await do_reverse(f, client, "r1", original.transfer_id)

    assert second.replayed is True
    assert second.transfer_id == first.transfer_id
    assert (second.from_balance, second.to_balance) == (first.from_balance, first.to_balance)
    assert await count(f, "SELECT count(*) FROM transfers WHERE kind = 'reversal'") == 1
    assert await balance_of(f, source) == 1000


async def test_same_key_for_a_different_reversal_is_rejected(
    session_factory: Factory,
) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)
    first = await do_transfer(f, client, "t1", source, target, 300)
    second = await do_transfer(f, client, "t2", source, target, 100)
    await do_reverse(f, client, "r", first.transfer_id)

    with pytest.raises(IdempotencyKeyReused):
        await do_reverse(f, client, "r", second.transfer_id)

    assert await balance_of(f, source) == 900


async def test_key_of_a_transfer_cannot_be_reused_for_a_reversal(
    session_factory: Factory,
) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)
    first = await do_transfer(f, client, "t1", source, target, 300)
    await do_transfer(f, client, "t2", source, target, 100)

    with pytest.raises(IdempotencyKeyReused):
        await do_reverse(f, client, "t2", first.transfer_id)

    assert await balance_of(f, source) == 600


async def test_a_reversal_cannot_be_reversed(session_factory: Factory) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)
    original = await do_transfer(f, client, "t1", source, target, 300)
    reversal = await do_reverse(f, client, "r1", original.transfer_id)

    with pytest.raises(TransferNotReversible):
        await do_reverse(f, client, "r2", reversal.transfer_id)

    assert await balance_of(f, source) == 1000


async def test_unknown_transfer_is_not_found(session_factory: Factory) -> None:
    f = session_factory
    client, _, _, _ = await setup(f, 1000)

    with pytest.raises(TransferNotFound):
        await do_reverse(f, client, "r1", 999_999)

    assert await count(f, "SELECT count(*) FROM idempotency_keys WHERE key = 'r1'") == 0


async def test_transfer_of_another_client_is_not_found(session_factory: Factory) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)
    original = await do_transfer(f, client, "t1", source, target, 300)
    other = await seed_other_client(f)

    with pytest.raises(TransferNotFound):
        await do_reverse(f, other, "r1", original.transfer_id)

    assert await balance_of(f, source) == 700
    assert await balance_of(f, target) == 300


async def test_reversal_fails_when_the_receiver_already_spent_the_money(
    session_factory: Factory,
) -> None:
    f = session_factory
    client, _, a, b = await setup(f, 1000)
    c = await seed_account(f, client)
    original = await do_transfer(f, client, "t1", a, b, 300)
    await do_transfer(f, client, "t2", b, c, 300)

    with pytest.raises(InsufficientFunds):
        await do_reverse(f, client, "r1", original.transfer_id)

    assert [await balance_of(f, x) for x in (a, b, c)] == [700, 0, 300]
    assert await count(f, "SELECT count(*) FROM transfers WHERE kind = 'reversal'") == 0
    assert await count(f, "SELECT count(*) FROM idempotency_keys WHERE key = 'r1'") == 0

    await do_transfer(f, client, "t3", c, b, 300)
    result = await do_reverse(f, client, "r1", original.transfer_id)

    assert result.replayed is False
    assert [await balance_of(f, x) for x in (a, b, c)] == [1000, 0, 0]


async def test_reversal_of_a_transfer_from_the_system_account(
    session_factory: Factory,
) -> None:
    f = session_factory
    client = await seed_client(f)
    system = await seed_system_account(f)
    user = await seed_account(f, client)
    original = await do_transfer(f, client, "t1", system, user, 500)

    await do_reverse(f, client, "r1", original.transfer_id)

    assert await balance_of(f, system) == 0
    assert await balance_of(f, user) == 0
    async with f() as session:
        assert await check_invariants(session) == []


async def test_failure_after_the_writes_rolls_the_reversal_back(
    session_factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)
    original = await do_transfer(f, client, "t1", source, target, 300)

    async def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("simulated failure after the reversal was written")

    monkeypatch.setattr(reversals_module, "store_response", boom)
    with pytest.raises(RuntimeError):
        await do_reverse(f, client, "r1", original.transfer_id)
    monkeypatch.undo()

    assert await balance_of(f, source) == 700
    assert await balance_of(f, target) == 300
    assert await count(f, "SELECT count(*) FROM transfers WHERE kind = 'reversal'") == 0
    assert await count(f, "SELECT count(*) FROM idempotency_keys WHERE key = 'r1'") == 0

    result = await do_reverse(f, client, "r1", original.transfer_id)
    assert result.replayed is False
    assert await balance_of(f, source) == 1000


@pytest.mark.concurrency
async def test_20_parallel_reversals_with_different_keys(
    concurrent_factory: Factory,
) -> None:
    f = concurrent_factory
    client, _, source, target = await setup(f, 5000)
    original = await do_transfer(f, client, "t1", source, target, 300)

    results = await run_parallel(
        f, [reverse_job(client, f"r{i}", original.transfer_id) for i in range(20)]
    )

    assert summary(results) == {"TransferResult": 1, "AlreadyReversed": 19}
    assert await count(f, "SELECT count(*) FROM transfers WHERE kind = 'reversal'") == 1
    assert await balance_of(f, source) == 5000
    assert await balance_of(f, target) == 0
    async with f() as session:
        assert await check_invariants(session) == []


@pytest.mark.concurrency
async def test_20_parallel_reversals_with_one_key(concurrent_factory: Factory) -> None:
    f = concurrent_factory
    client, _, source, target = await setup(f, 5000)
    original = await do_transfer(f, client, "t1", source, target, 300)

    results = await run_parallel(
        f, [reverse_job(client, "same", original.transfer_id) for _ in range(20)]
    )

    assert summary(results) == {"TransferResult": 20}
    ok = [r for r in results if isinstance(r, TransferResult)]
    assert len({r.transfer_id for r in ok}) == 1
    assert sum(r.replayed for r in ok) == 19
    assert await count(f, "SELECT count(*) FROM transfers WHERE kind = 'reversal'") == 1
    assert await balance_of(f, source) == 5000
    async with f() as session:
        assert await check_invariants(session) == []


@pytest.mark.concurrency
async def test_reversal_racing_with_a_spend_of_the_same_money(
    concurrent_factory: Factory,
) -> None:
    f = concurrent_factory
    client, _, a, b = await setup(f, 1000)
    c = await seed_account(f, client)
    original = await do_transfer(f, client, "t1", a, b, 100)

    results = await run_parallel(
        f,
        [
            reverse_job(client, "r1", original.transfer_id),
            transfer_job(client, "spend", b, c, 100),
        ],
    )

    # Whoever locks the receiver first wins; the other one is rejected.
    assert summary(results) == {"TransferResult": 1, "InsufficientFunds": 1}
    balances = (await balance_of(f, a), await balance_of(f, b), await balance_of(f, c))
    assert balances in {(1000, 0, 0), (900, 0, 100)}
    async with f() as session:
        assert await check_invariants(session) == []
