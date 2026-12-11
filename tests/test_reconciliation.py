from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import text

from ledger.cli import run_reconciliation
from ledger.services.reconciliation import ReconciliationReport, reconcile
from ledger.services.reversals import reverse_transfer
from ledger.services.transfers import transfer
from tests.service_helpers import (
    Factory,
    fetch_rows,
    fund,
    make_capture,
    make_hold,
    make_void,
    seed_account,
    seed_client,
    seed_system_account,
)


async def build_ledger(f: Factory) -> None:
    """3 accounts, 5 transfers (2 fundings, 2 transfers, 1 reversal), 10 entries."""
    client = await seed_client(f)
    system = await seed_system_account(f)
    source = await seed_account(f, client)
    target = await seed_account(f, client)
    await fund(f, client, system, source, 1000)
    await fund(f, client, system, target, 500)
    async with f() as session:
        first = await transfer(
            session,
            client_id=client,
            idempotency_key="t1",
            from_account_id=source,
            to_account_id=target,
            amount=300,
        )
    async with f() as session:
        await transfer(
            session,
            client_id=client,
            idempotency_key="t2",
            from_account_id=target,
            to_account_id=source,
            amount=100,
        )
    async with f() as session:
        await reverse_transfer(
            session, client_id=client, idempotency_key="r1", transfer_id=first.transfer_id
        )


async def report_of(f: Factory) -> ReconciliationReport:
    async with f() as session:
        return await reconcile(session)


async def flagged(f: Factory) -> set[str]:
    report = await report_of(f)
    return {check.name for check in report.checks if check.violations}


async def tamper(f: Factory, sql: str) -> None:
    """Corrupt the data the way a bug or a manual edit would (triggers disabled)."""
    async with f() as session:
        await session.execute(text("SET LOCAL session_replication_role = replica"))
        await session.execute(text(sql))
        await session.commit()


async def test_clean_ledger_passes(session_factory: Factory) -> None:
    f = session_factory
    await build_ledger(f)

    report = await report_of(f)

    assert report.ok
    assert (report.accounts_checked, report.transfers_checked, report.entries_checked) == (
        3,
        5,
        10,
    )
    assert {check.name for check in report.checks} == {
        "balance_matches_entries",
        "balance_after_is_running_sum",
        "transfers_sum_to_zero",
        "regular_accounts_non_negative",
        "reversals_mirror_original",
        "transfers_have_entries",
        "total_balance_is_zero",
        "audit_matches_transfers",
        "held_matches_active_holds",
        "available_balance_non_negative",
        "captured_holds_match_entries",
        "hold_and_void_have_no_entries",
    }


@pytest.mark.parametrize(
    ("sql", "expected", "exact"),
    [
        pytest.param(
            "UPDATE accounts SET balance = balance + 1 "
            "WHERE id = (SELECT min(id) FROM accounts WHERE client_id IS NOT NULL)",
            {"balance_matches_entries", "total_balance_is_zero"},
            True,
            id="account-balance-edited",
        ),
        pytest.param(
            "UPDATE entries SET balance_after = balance_after + 5 "
            "WHERE id = (SELECT max(id) FROM entries)",
            {"balance_after_is_running_sum"},
            True,
            id="balance-after-edited",
        ),
        pytest.param(
            "UPDATE entries SET amount = amount + 1 WHERE id = (SELECT min(id) FROM entries)",
            {
                "transfers_sum_to_zero",
                "balance_matches_entries",
                "balance_after_is_running_sum",
            },
            False,
            id="entry-amount-edited",
        ),
        pytest.param(
            "UPDATE entries SET amount = amount - 1 WHERE id = ("
            "SELECT max(e.id) FROM entries e JOIN transfers t ON t.id = e.transfer_id "
            "WHERE t.kind = 'reversal')",
            {"reversals_mirror_original", "transfers_sum_to_zero"},
            False,
            id="reversal-entry-edited",
        ),
        pytest.param(
            "INSERT INTO transfers (client_id, idempotency_key, kind) "
            "SELECT client_id, 'orphan', 'transfer' FROM transfers LIMIT 1",
            {"transfers_have_entries", "audit_matches_transfers"},
            True,
            id="transfer-without-entries",
        ),
    ],
)
async def test_corruption_is_detected(
    session_factory: Factory, sql: str, expected: set[str], exact: bool
) -> None:
    f = session_factory
    await build_ledger(f)
    assert await flagged(f) == set()

    await tamper(f, sql)

    found = await flagged(f)
    if exact:
        assert found == expected
    else:
        assert expected <= found


async def test_report_contains_samples_of_the_violations(session_factory: Factory) -> None:
    f = session_factory
    await build_ledger(f)
    await tamper(
        f,
        "UPDATE accounts SET balance = balance + 1 "
        "WHERE id = (SELECT min(id) FROM accounts WHERE client_id IS NOT NULL)",
    )

    report = await report_of(f)

    check = next(c for c in report.checks if c.name == "balance_matches_entries")
    assert check.violations == 1
    assert len(check.samples) == 1
    assert "balance" in check.samples[0]


async def test_cli_exit_code_and_output(
    session_factory: Factory, capsys: pytest.CaptureFixture[str]
) -> None:
    f = session_factory
    await build_ledger(f)

    assert await run_reconciliation(f) == 0
    assert "RECONCILIATION OK" in capsys.readouterr().out

    await tamper(
        f,
        "UPDATE accounts SET balance = balance + 1 "
        "WHERE id = (SELECT min(id) FROM accounts WHERE client_id IS NOT NULL)",
    )

    assert await run_reconciliation(f) == 1
    output = capsys.readouterr().out
    assert "RECONCILIATION FAILED" in output
    assert "balance_matches_entries" in output


@pytest.mark.concurrency
async def test_reconciliation_is_consistent_while_transfers_run(
    concurrent_factory: Factory,
) -> None:
    f = concurrent_factory
    client = await seed_client(f)
    system = await seed_system_account(f)
    a = await seed_account(f, client)
    b = await seed_account(f, client)
    await fund(f, client, system, a, 100_000)
    await fund(f, client, system, b, 100_000)

    stop = asyncio.Event()
    reports: list[ReconciliationReport] = []

    async def watcher() -> None:
        while not stop.is_set():
            async with f() as session:
                reports.append(await reconcile(session))

    async def worker(i: int) -> None:
        src, dst = (a, b) if i % 2 == 0 else (b, a)
        async with f() as session:
            await transfer(
                session,
                client_id=client,
                idempotency_key=f"w{i}",
                from_account_id=src,
                to_account_id=dst,
                amount=1,
            )

    watching = asyncio.create_task(watcher())
    try:
        await asyncio.wait_for(asyncio.gather(*(worker(i) for i in range(60))), timeout=60)
    finally:
        stop.set()
        await watching

    assert reports
    failures = [c for r in reports for c in r.checks if c.violations]
    assert failures == []


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM audit_log WHERE transfer_id = (SELECT min(id) FROM transfers)",
        "UPDATE audit_log SET idempotency_key = 'forged' "
        "WHERE transfer_id = (SELECT min(id) FROM transfers)",
    ],
    ids=["audit-row-removed", "audit-row-forged"],
)
async def test_audit_tampering_is_detected(session_factory: Factory, sql: str) -> None:
    f = session_factory
    await build_ledger(f)
    await tamper(f, sql)
    assert await flagged(f) == {"audit_matches_transfers"}


async def build_ledger_with_holds(f: Factory) -> None:
    """build_ledger plus a captured and a voided hold (+4 transfers, +2 entries)."""
    await build_ledger(f)
    rows = await fetch_rows(
        f,
        "SELECT (SELECT min(id) FROM api_clients), min(id), max(id) "
        "FROM accounts WHERE client_id IS NOT NULL",
    )
    client, source, target = (int(x) for x in rows[0])
    first = await make_hold(f, client, "h1", source, target, 100)
    await make_capture(f, client, "c1", first.hold_id)
    second = await make_hold(f, client, "h2", source, target, 50)
    await make_void(f, client, "v1", second.hold_id)


async def test_clean_ledger_with_holds_passes(session_factory: Factory) -> None:
    f = session_factory
    await build_ledger_with_holds(f)

    report = await report_of(f)

    assert report.ok
    assert (report.accounts_checked, report.transfers_checked, report.entries_checked) == (
        3,
        9,
        12,
    )


@pytest.mark.parametrize(
    ("sql", "expected", "exact"),
    [
        pytest.param(
            "UPDATE accounts SET held = held + 5 "
            "WHERE id = (SELECT min(id) FROM accounts WHERE client_id IS NOT NULL)",
            {"held_matches_active_holds"},
            True,
            id="held-edited",
        ),
        pytest.param(
            "UPDATE entries SET amount = amount + 1 WHERE amount > 0 AND transfer_id = "
            "(SELECT settle_transfer_id FROM holds WHERE status = 'captured' LIMIT 1)",
            {"captured_holds_match_entries"},
            False,
            id="captured-hold-entry-edited",
        ),
        pytest.param(
            "INSERT INTO entries (transfer_id, account_id, amount, currency, balance_after) "
            "SELECT hold_transfer_id, source_account_id, 1, currency, 0 FROM holds LIMIT 1",
            {"hold_and_void_have_no_entries"},
            False,
            id="hold-with-an-entry",
        ),
    ],
)
async def test_hold_corruption_is_detected(
    session_factory: Factory, sql: str, expected: set[str], exact: bool
) -> None:
    f = session_factory
    await build_ledger_with_holds(f)
    assert await flagged(f) == set()

    await tamper(f, sql)

    found = await flagged(f)
    if exact:
        assert found == expected
    else:
        assert expected <= found
