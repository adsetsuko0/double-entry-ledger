from __future__ import annotations

import pytest
from sqlalchemy import text

from ledger.domain.errors import IdempotencyKeyReused, InsufficientFunds, InvalidAmount
from ledger.services import transfers as transfers_module
from ledger.services.reconciliation import check_invariants
from ledger.services.transfers import TransferResult, transfer
from tests.service_helpers import (
    Factory,
    balance_of,
    fund,
    run_parallel,
    seed_account,
    seed_client,
    seed_system_account,
    summary,
    transfer_job,
)

# Note: service_helpers.fund() uses the key "fund-<account id>", so call it only
# once per account; use do_transfer() with an explicit key for further top-ups.


async def scalar(factory: Factory, sql: str, **params: object) -> int:
    async with factory() as session:
        value = (await session.execute(text(sql), params)).scalar_one()
    return int(value)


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


async def test_replay_returns_same_result_without_second_transfer(
    session_factory: Factory,
) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)

    first = await do_transfer(f, client, "k", source, target, 300)
    second = await do_transfer(f, client, "k", source, target, 300)

    assert first.replayed is False
    assert second.replayed is True
    assert second.transfer_id == first.transfer_id
    assert (second.from_balance, second.to_balance) == (first.from_balance, first.to_balance)
    assert await balance_of(f, source) == 700
    assert await balance_of(f, target) == 300
    count = await scalar(f, "SELECT count(*) FROM transfers WHERE idempotency_key = :k", k="k")
    assert count == 1


@pytest.mark.parametrize("variant", ["amount", "target", "source"])
async def test_same_key_with_different_body_is_rejected(
    session_factory: Factory, variant: str
) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)
    other = await seed_account(f, client)
    await do_transfer(f, client, "k", source, target, 100)

    different: dict[str, tuple[int, int, int]] = {
        "amount": (source, target, 200),
        "target": (source, other, 100),
        "source": (other, target, 100),
    }
    src, dst, amount = different[variant]
    with pytest.raises(IdempotencyKeyReused):
        await do_transfer(f, client, "k", src, dst, amount)

    assert await balance_of(f, source) == 900
    assert await balance_of(f, target) == 100


async def test_replay_returns_the_original_balances(session_factory: Factory) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)

    first = await do_transfer(f, client, "k1", source, target, 100)
    await do_transfer(f, client, "k2", source, target, 50)
    replay = await do_transfer(f, client, "k1", source, target, 100)

    assert replay.replayed is True
    assert replay.from_balance == first.from_balance == 900
    assert await balance_of(f, source) == 850


async def test_same_key_for_different_clients_does_not_conflict(
    session_factory: Factory,
) -> None:
    f = session_factory
    client_a, system, source_a, target_a = await setup(f, 1000)
    client_b = await seed_other_client(f)
    source_b = await seed_account(f, client_b)
    target_b = await seed_account(f, client_b)
    await fund(f, client_b, system, source_b, 1000)

    first = await do_transfer(f, client_a, "k", source_a, target_a, 100)
    second = await do_transfer(f, client_b, "k", source_b, target_b, 100)

    assert first.replayed is False
    assert second.replayed is False
    assert first.transfer_id != second.transfer_id
    assert await balance_of(f, source_a) == 900
    assert await balance_of(f, source_b) == 900


async def test_business_error_does_not_claim_the_key(session_factory: Factory) -> None:
    f = session_factory
    client, system, source, target = await setup(f, 100)

    with pytest.raises(InsufficientFunds):
        await do_transfer(f, client, "k", source, target, 500)
    assert await scalar(f, "SELECT count(*) FROM idempotency_keys WHERE key = :k", k="k") == 0

    await do_transfer(f, client, "topup", system, source, 1000)
    result = await do_transfer(f, client, "k", source, target, 500)

    assert result.replayed is False
    assert await balance_of(f, source) == 600


async def test_invalid_request_does_not_claim_the_key(session_factory: Factory) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 100)

    with pytest.raises(InvalidAmount):
        await do_transfer(f, client, "k", source, target, 0)

    assert await scalar(f, "SELECT count(*) FROM idempotency_keys WHERE key = :k", k="k") == 0


async def test_failure_after_claiming_the_key_releases_it(
    session_factory: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = session_factory
    client, _, source, target = await setup(f, 1000)

    async def boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("simulated failure after the key was claimed")

    monkeypatch.setattr(transfers_module, "_insert_entries", boom)
    with pytest.raises(RuntimeError):
        await do_transfer(f, client, "k", source, target, 300)
    monkeypatch.undo()

    assert await scalar(f, "SELECT count(*) FROM idempotency_keys WHERE key = :k", k="k") == 0
    assert await scalar(f, "SELECT count(*) FROM transfers WHERE idempotency_key = :k", k="k") == 0
    assert await balance_of(f, source) == 1000

    result = await do_transfer(f, client, "k", source, target, 300)
    assert result.replayed is False
    assert await balance_of(f, source) == 700


@pytest.mark.concurrency
async def test_20_parallel_identical_requests_create_one_transfer(
    concurrent_factory: Factory,
) -> None:
    f = concurrent_factory
    client, _, source, target = await setup(f, 5000)

    results = await run_parallel(
        f, [transfer_job(client, "same", source, target, 100) for _ in range(20)]
    )

    assert summary(results) == {"TransferResult": 20}
    ok = [r for r in results if isinstance(r, TransferResult)]
    assert len({r.transfer_id for r in ok}) == 1
    assert sum(r.replayed for r in ok) == 19
    assert await balance_of(f, source) == 4900
    assert await balance_of(f, target) == 100
    count = await scalar(f, "SELECT count(*) FROM transfers WHERE idempotency_key = :k", k="same")
    assert count == 1
    async with f() as session:
        assert await check_invariants(session) == []


@pytest.mark.concurrency
async def test_parallel_requests_with_one_key_and_two_bodies(
    concurrent_factory: Factory,
) -> None:
    f = concurrent_factory
    client, _, source, target = await setup(f, 5000)

    jobs = [
        transfer_job(client, "same", source, target, 100 if i % 2 == 0 else 200) for i in range(20)
    ]
    results = await run_parallel(f, jobs)

    # Whichever body wins, its 10 requests succeed (1 original + 9 replays)
    # and the other body's 10 requests are rejected.
    assert summary(results) == {"TransferResult": 10, "IdempotencyKeyReused": 10}
    ok = [r for r in results if isinstance(r, TransferResult)]
    assert len({r.transfer_id for r in ok}) == 1
    winning_amount = await scalar(
        f,
        "SELECT -amount FROM entries WHERE account_id = :a AND transfer_id = :t",
        a=source,
        t=ok[0].transfer_id,
    )
    assert winning_amount in (100, 200)
    assert await balance_of(f, source) == 5000 - winning_amount
    count = await scalar(f, "SELECT count(*) FROM transfers WHERE idempotency_key = :k", k="same")
    assert count == 1
    async with f() as session:
        assert await check_invariants(session) == []
