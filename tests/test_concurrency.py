from __future__ import annotations

import pytest

from ledger.services.reconciliation import check_invariants
from tests.service_helpers import (
    Factory,
    Job,
    balance_of,
    fund,
    run_parallel,
    seed_account,
    seed_client,
    seed_system_account,
    summary,
    transfer_job,
)

pytestmark = pytest.mark.concurrency


async def assert_invariants(factory: Factory) -> None:
    async with factory() as session:
        assert await check_invariants(session) == []


async def test_100_parallel_debits_from_one_account(concurrent_factory: Factory) -> None:
    f = concurrent_factory
    client = await seed_client(f)
    system = await seed_system_account(f)
    source = await seed_account(f, client)
    target = await seed_account(f, client)
    await fund(f, client, system, source, 5000)

    results = await run_parallel(
        f, [transfer_job(client, f"k{i}", source, target, 100) for i in range(100)]
    )

    assert summary(results) == {"TransferResult": 50, "InsufficientFunds": 50}
    assert await balance_of(f, source) == 0
    assert await balance_of(f, target) == 5000
    await assert_invariants(f)


async def test_opposite_transfers_do_not_deadlock(concurrent_factory: Factory) -> None:
    f = concurrent_factory
    client = await seed_client(f)
    system = await seed_system_account(f)
    a = await seed_account(f, client)
    b = await seed_account(f, client)
    await fund(f, client, system, a, 10_000)
    await fund(f, client, system, b, 10_000)

    jobs = [transfer_job(client, f"ab{i}", a, b, 100) for i in range(60)]
    jobs += [transfer_job(client, f"ba{i}", b, a, 100) for i in range(40)]
    results = await run_parallel(f, jobs)

    assert summary(results) == {"TransferResult": 100}
    assert await balance_of(f, a) == 8000
    assert await balance_of(f, b) == 12_000
    await assert_invariants(f)


async def test_many_senders_to_one_receiver(concurrent_factory: Factory) -> None:
    f = concurrent_factory
    client = await seed_client(f)
    system = await seed_system_account(f)
    receiver = await seed_account(f, client)
    senders = [await seed_account(f, client) for _ in range(50)]
    for sender in senders:
        await fund(f, client, system, sender, 100)

    results = await run_parallel(
        f, [transfer_job(client, f"k{i}", s, receiver, 100) for i, s in enumerate(senders)]
    )

    assert summary(results) == {"TransferResult": 50}
    assert await balance_of(f, receiver) == 5000
    await assert_invariants(f)


async def test_one_sender_to_many_receivers(concurrent_factory: Factory) -> None:
    f = concurrent_factory
    client = await seed_client(f)
    system = await seed_system_account(f)
    sender = await seed_account(f, client)
    receivers = [await seed_account(f, client) for _ in range(50)]
    await fund(f, client, system, sender, 5000)

    results = await run_parallel(
        f, [transfer_job(client, f"k{i}", sender, r, 100) for i, r in enumerate(receivers)]
    )

    assert summary(results) == {"TransferResult": 50}
    assert await balance_of(f, sender) == 0
    for receiver in receivers:
        assert await balance_of(f, receiver) == 100
    await assert_invariants(f)


async def test_ring_of_transfers_does_not_deadlock(concurrent_factory: Factory) -> None:
    f = concurrent_factory
    client = await seed_client(f)
    system = await seed_system_account(f)
    a = await seed_account(f, client)
    b = await seed_account(f, client)
    c = await seed_account(f, client)
    for account in (a, b, c):
        await fund(f, client, system, account, 10_000)

    jobs: list[Job] = []
    for i in range(30):
        jobs.append(transfer_job(client, f"ab{i}", a, b, 100))
        jobs.append(transfer_job(client, f"bc{i}", b, c, 100))
        jobs.append(transfer_job(client, f"ca{i}", c, a, 100))
    results = await run_parallel(f, jobs)

    assert summary(results) == {"TransferResult": 90}
    for account in (a, b, c):
        assert await balance_of(f, account) == 10_000
    await assert_invariants(f)


async def test_self_transfers_mixed_with_normal_ones(concurrent_factory: Factory) -> None:
    f = concurrent_factory
    client = await seed_client(f)
    system = await seed_system_account(f)
    a = await seed_account(f, client)
    b = await seed_account(f, client)
    await fund(f, client, system, a, 10_000)

    jobs = [transfer_job(client, f"self{i}", a, a, 100) for i in range(20)]
    jobs += [transfer_job(client, f"ab{i}", a, b, 100) for i in range(30)]
    results = await run_parallel(f, jobs)

    assert summary(results) == {"TransferResult": 30, "SameAccountTransfer": 20}
    assert await balance_of(f, a) == 7000
    assert await balance_of(f, b) == 3000
    await assert_invariants(f)
