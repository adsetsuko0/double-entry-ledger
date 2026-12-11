from __future__ import annotations

import pytest

from ledger.domain.errors import (
    AccountNotFound,
    CurrencyMismatch,
    HoldNotActive,
    HoldNotFound,
    IdempotencyKeyReused,
    InsufficientFunds,
    InvalidAmount,
    SameAccountTransfer,
)
from ledger.services import holds as holds_module
from ledger.services.holds import HoldResult
from ledger.services.reconciliation import check_invariants
from tests.service_helpers import (
    Factory,
    balance_of,
    capture_job,
    count_rows,
    do_reverse,
    do_transfer,
    fetch_rows,
    fund,
    held_of,
    hold_job,
    make_capture,
    make_hold,
    make_void,
    run_parallel,
    seed_account,
    seed_client,
    seed_other_client,
    seed_system_account,
    summary,
    transfer_job,
    void_job,
)


async def setup(factory: Factory, funds: int) -> tuple[int, int, int, int]:
    """Return (client, system account, funded source, empty target)."""
    client = await seed_client(factory)
    system = await seed_system_account(factory)
    source = await seed_account(factory, client)
    target = await seed_account(factory, client)
    await fund(factory, client, system, source, funds)
    return client, system, source, target


async def assert_consistent(factory: Factory) -> None:
    async with factory() as session:
        assert await check_invariants(session) == []


async def test_hold_reserves_without_moving_money(session_factory: Factory) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)

    hold = await make_hold(f, client, "h1", source, target, 300)

    assert (hold.status, hold.replayed) == ("active", False)
    assert await balance_of(f, source) == 1000
    assert await held_of(f, source) == 300
    assert await balance_of(f, target) == 0
    rows = await fetch_rows(
        f,
        "SELECT status, amount, hold_transfer_id, settle_transfer_id FROM holds WHERE id = :id",
        id=hold.hold_id,
    )
    assert rows == [("active", 300, hold.transfer_id, None)]
    kind = await fetch_rows(f, "SELECT kind FROM transfers WHERE id = :id", id=hold.transfer_id)
    assert kind == [("hold",)]
    entries = "SELECT count(*) FROM entries WHERE transfer_id = :t"
    assert await count_rows(f, entries, t=hold.transfer_id) == 0
    await assert_consistent(f)


async def test_hold_cannot_exceed_the_available_funds(session_factory: Factory) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)
    await make_hold(f, client, "h1", source, target, 600)

    with pytest.raises(InsufficientFunds):
        await make_hold(f, client, "h2", source, target, 401)

    assert await count_rows(f, "SELECT count(*) FROM idempotency_keys WHERE key = 'h2'") == 0
    await make_hold(f, client, "h3", source, target, 400)
    assert await held_of(f, source) == 1000


async def test_held_money_cannot_be_spent_by_a_transfer(session_factory: Factory) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)
    other = await seed_account(f, client)
    await make_hold(f, client, "h1", source, target, 300)

    with pytest.raises(InsufficientFunds):
        await do_transfer(f, client, "t1", source, other, 800)
    await do_transfer(f, client, "t2", source, other, 700)

    assert await balance_of(f, source) == 300
    assert await held_of(f, source) == 300
    await assert_consistent(f)


async def test_capture_moves_the_held_money(session_factory: Factory) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)
    hold = await make_hold(f, client, "h1", source, target, 300)

    captured = await make_capture(f, client, "c1", hold.hold_id)

    assert (captured.status, captured.hold_id) == ("captured", hold.hold_id)
    assert captured.transfer_id != hold.transfer_id
    assert await balance_of(f, source) == 700
    assert await held_of(f, source) == 0
    assert await balance_of(f, target) == 300
    entries = await fetch_rows(
        f,
        "SELECT account_id, amount, balance_after FROM entries "
        "WHERE transfer_id = :t ORDER BY account_id",
        t=captured.transfer_id,
    )
    assert entries == [(source, -300, 700), (target, 300, 300)]
    rows = await fetch_rows(
        f, "SELECT status, settle_transfer_id FROM holds WHERE id = :id", id=hold.hold_id
    )
    assert rows == [("captured", captured.transfer_id)]
    kind = await fetch_rows(f, "SELECT kind FROM transfers WHERE id = :id", id=captured.transfer_id)
    assert kind == [("capture",)]
    await assert_consistent(f)


async def test_void_releases_the_money(session_factory: Factory) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)
    other = await seed_account(f, client)
    hold = await make_hold(f, client, "h1", source, target, 300)

    voided = await make_void(f, client, "v1", hold.hold_id)

    assert voided.status == "voided"
    assert await balance_of(f, source) == 1000
    assert await held_of(f, source) == 0
    assert await balance_of(f, target) == 0
    entries = "SELECT count(*) FROM entries WHERE transfer_id = :t"
    assert await count_rows(f, entries, t=voided.transfer_id) == 0
    await do_transfer(f, client, "t1", source, other, 1000)
    await assert_consistent(f)


@pytest.mark.parametrize(
    ("first", "second"),
    [("capture", "capture"), ("capture", "void"), ("void", "capture"), ("void", "void")],
)
async def test_a_settled_hold_cannot_be_settled_again(
    session_factory: Factory, first: str, second: str
) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)
    hold = await make_hold(f, client, "h1", source, target, 300)
    settle = {"capture": make_capture, "void": make_void}

    await settle[first](f, client, "k1", hold.hold_id)
    with pytest.raises(HoldNotActive):
        await settle[second](f, client, "k2", hold.hold_id)

    assert await count_rows(f, "SELECT count(*) FROM idempotency_keys WHERE key = 'k2'") == 0
    expected = (700, 300) if first == "capture" else (1000, 0)
    assert (await balance_of(f, source), await balance_of(f, target)) == expected
    assert await held_of(f, source) == 0


async def test_replay_of_every_operation(session_factory: Factory) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)

    first = await make_hold(f, client, "h1", source, target, 300)
    again = await make_hold(f, client, "h1", source, target, 300)
    assert again == HoldResult(first.hold_id, first.transfer_id, "active", replayed=True)
    assert await held_of(f, source) == 300
    assert await count_rows(f, "SELECT count(*) FROM holds") == 1

    captured = await make_capture(f, client, "c1", first.hold_id)
    captured_again = await make_capture(f, client, "c1", first.hold_id)
    assert captured_again == HoldResult(
        first.hold_id, captured.transfer_id, "captured", replayed=True
    )
    assert await balance_of(f, source) == 700

    second = await make_hold(f, client, "h2", source, target, 200)
    voided = await make_void(f, client, "v1", second.hold_id)
    voided_again = await make_void(f, client, "v1", second.hold_id)
    assert voided_again == HoldResult(second.hold_id, voided.transfer_id, "voided", replayed=True)
    assert await held_of(f, source) == 0
    audit = "SELECT count(*) FROM audit_log WHERE idempotency_key = :k"
    assert await count_rows(f, audit, k="h1") == 1
    assert await count_rows(f, audit, k="c1") == 1
    assert await count_rows(f, audit, k="v1") == 1


async def test_a_key_cannot_be_used_for_another_operation(session_factory: Factory) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)
    hold = await make_hold(f, client, "k", source, target, 300)

    with pytest.raises(IdempotencyKeyReused):
        await make_capture(f, client, "k", hold.hold_id)
    assert await held_of(f, source) == 300

    await do_transfer(f, client, "t1", source, target, 100)
    with pytest.raises(IdempotencyKeyReused):
        await make_hold(f, client, "t1", source, target, 100)


async def test_invalid_hold_requests_are_rejected(session_factory: Factory) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)
    euro = await seed_account(f, client, currency="EUR")

    with pytest.raises(InvalidAmount):
        await make_hold(f, client, "k", source, target, 0)
    with pytest.raises(SameAccountTransfer):
        await make_hold(f, client, "k", source, source, 10)
    with pytest.raises(AccountNotFound):
        await make_hold(f, client, "k", source, 999_999, 10)
    with pytest.raises(AccountNotFound):
        await make_hold(f, client, "k", 999_999, target, 10)
    with pytest.raises(CurrencyMismatch):
        await make_hold(f, client, "k", source, euro, 10)

    assert await count_rows(f, "SELECT count(*) FROM idempotency_keys WHERE key = 'k'") == 0
    assert await count_rows(f, "SELECT count(*) FROM holds") == 0
    assert await held_of(f, source) == 0


async def test_another_client_cannot_settle_a_hold(session_factory: Factory) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)
    other = await seed_other_client(f)
    hold = await make_hold(f, client, "h1", source, target, 300)

    with pytest.raises(HoldNotFound):
        await make_capture(f, other, "c1", hold.hold_id)
    with pytest.raises(HoldNotFound):
        await make_void(f, other, "v1", hold.hold_id)
    with pytest.raises(HoldNotFound):
        await make_capture(f, client, "c2", 999_999)

    assert await held_of(f, source) == 300


async def test_reversal_fails_while_the_receivers_money_is_held(
    session_factory: Factory,
) -> None:
    f = session_factory
    client, _, a, b = await setup(f, 1000)
    c = await seed_account(f, client)
    original = await do_transfer(f, client, "t1", a, b, 300)
    hold = await make_hold(f, client, "h1", b, c, 300)

    with pytest.raises(InsufficientFunds):
        await do_reverse(f, client, "r1", original.transfer_id)
    assert (await balance_of(f, a), await balance_of(f, b)) == (700, 300)

    await make_void(f, client, "v1", hold.hold_id)
    await do_reverse(f, client, "r1", original.transfer_id)
    assert (await balance_of(f, a), await balance_of(f, b)) == (1000, 0)


async def test_failure_inside_capture_rolls_everything_back(
    session_factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)
    hold = await make_hold(f, client, "h1", source, target, 300)

    async def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("simulated failure after the money was moved")

    monkeypatch.setattr(holds_module, "store_payload", boom)
    with pytest.raises(RuntimeError):
        await make_capture(f, client, "c1", hold.hold_id)
    monkeypatch.undo()

    assert (await balance_of(f, source), await balance_of(f, target)) == (1000, 0)
    assert await held_of(f, source) == 300
    status = await fetch_rows(f, "SELECT status FROM holds WHERE id = :id", id=hold.hold_id)
    assert status == [("active",)]
    assert await count_rows(f, "SELECT count(*) FROM transfers WHERE kind = 'capture'") == 0
    assert await count_rows(f, "SELECT count(*) FROM idempotency_keys WHERE key = 'c1'") == 0

    captured = await make_capture(f, client, "c1", hold.hold_id)
    assert captured.replayed is False


async def test_hold_capture_and_void_are_audited(session_factory: Factory) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)

    first = await make_hold(f, client, "op-hold", source, target, 300)
    await make_capture(f, client, "op-capture", first.hold_id)
    second = await make_hold(f, client, "op-hold2", source, target, 100)
    await make_void(f, client, "op-void", second.hold_id)

    rows = await fetch_rows(
        f,
        "SELECT idempotency_key, action FROM audit_log "
        "WHERE idempotency_key LIKE 'op-%' ORDER BY id",
    )
    assert rows == [
        ("op-hold", "hold"),
        ("op-capture", "capture"),
        ("op-hold2", "hold"),
        ("op-void", "void"),
    ]


# ------------------------------------------------------------------ concurrency


@pytest.mark.concurrency
async def test_100_parallel_holds_cannot_exceed_the_funds(concurrent_factory: Factory) -> None:
    f = concurrent_factory
    client, _, source, target = await setup(f, 5000)

    results = await run_parallel(
        f, [hold_job(client, f"h{i}", source, target, 100) for i in range(100)]
    )

    assert summary(results) == {"HoldResult": 50, "InsufficientFunds": 50}
    assert await held_of(f, source) == 5000
    assert await balance_of(f, source) == 5000
    await assert_consistent(f)


@pytest.mark.concurrency
async def test_opposite_holds_do_not_deadlock(concurrent_factory: Factory) -> None:
    f = concurrent_factory
    client, system, a, b = await setup(f, 10_000)
    await fund(f, client, system, b, 10_000)

    jobs = [hold_job(client, f"ab{i}", a, b, 100) for i in range(20)]
    jobs += [hold_job(client, f"ba{i}", b, a, 100) for i in range(20)]
    results = await run_parallel(f, jobs)

    assert summary(results) == {"HoldResult": 40}
    assert (await held_of(f, a), await held_of(f, b)) == (2000, 2000)
    await assert_consistent(f)


@pytest.mark.concurrency
async def test_20_parallel_captures_with_different_keys(concurrent_factory: Factory) -> None:
    f = concurrent_factory
    client, _, source, target = await setup(f, 5000)
    hold = await make_hold(f, client, "h1", source, target, 300)

    results = await run_parallel(f, [capture_job(client, f"c{i}", hold.hold_id) for i in range(20)])

    assert summary(results) == {"HoldResult": 1, "HoldNotActive": 19}
    assert await balance_of(f, source) == 4700
    assert await balance_of(f, target) == 300
    assert await held_of(f, source) == 0
    assert await count_rows(f, "SELECT count(*) FROM transfers WHERE kind = 'capture'") == 1
    await assert_consistent(f)


@pytest.mark.concurrency
async def test_20_parallel_captures_with_one_key(concurrent_factory: Factory) -> None:
    f = concurrent_factory
    client, _, source, target = await setup(f, 5000)
    hold = await make_hold(f, client, "h1", source, target, 300)

    results = await run_parallel(f, [capture_job(client, "same", hold.hold_id) for _ in range(20)])

    assert summary(results) == {"HoldResult": 20}
    ok = [r for r in results if isinstance(r, HoldResult)]
    assert len({r.transfer_id for r in ok}) == 1
    assert sum(r.replayed for r in ok) == 19
    assert await balance_of(f, target) == 300
    await assert_consistent(f)


@pytest.mark.concurrency
async def test_capture_racing_with_void(concurrent_factory: Factory) -> None:
    f = concurrent_factory
    client, _, source, target = await setup(f, 1000)
    hold = await make_hold(f, client, "h1", source, target, 300)

    results = await run_parallel(
        f,
        [capture_job(client, "c", hold.hold_id), void_job(client, "v", hold.hold_id)],
    )

    assert summary(results) == {"HoldResult": 1, "HoldNotActive": 1}
    assert (await balance_of(f, source), await balance_of(f, target)) in {(700, 300), (1000, 0)}
    assert await held_of(f, source) == 0
    await assert_consistent(f)


@pytest.mark.concurrency
async def test_parallel_captures_of_different_holds(concurrent_factory: Factory) -> None:
    f = concurrent_factory
    client, _, source, target = await setup(f, 1000)
    holds = [await make_hold(f, client, f"h{i}", source, target, 10) for i in range(50)]

    results = await run_parallel(
        f, [capture_job(client, f"c{i}", h.hold_id) for i, h in enumerate(holds)]
    )

    assert summary(results) == {"HoldResult": 50}
    assert (await balance_of(f, source), await balance_of(f, target)) == (500, 500)
    assert await held_of(f, source) == 0
    await assert_consistent(f)


@pytest.mark.concurrency
async def test_hold_racing_with_a_transfer_of_the_same_money(
    concurrent_factory: Factory,
) -> None:
    f = concurrent_factory
    client, _, source, target = await setup(f, 1000)
    other = await seed_account(f, client)

    results = await run_parallel(
        f,
        [
            hold_job(client, "h", source, target, 600),
            transfer_job(client, "t", source, other, 600),
        ],
    )

    outcome = summary(results)
    assert outcome.get("InsufficientFunds") == 1
    assert sum(outcome.values()) == 2
    assert (await balance_of(f, source), await held_of(f, source)) in {(1000, 600), (400, 0)}
    await assert_consistent(f)
