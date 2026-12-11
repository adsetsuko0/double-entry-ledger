"""Reconciliation time on a large synthetic ledger, and detection of injected corruption.

Usage: uv run python bench/reconcile_bench.py [transfers=500000] [accounts=1000] [runs=3]
The ledger has 2 * transfers entries (each transfer moves money from a system
account to one of the user accounts), consistent in every respect.

WARNING: wipes the database from DATABASE_URL (local databases only).
"""

import asyncio
import statistics
import sys

import asyncpg
from _common import DSN, assert_local_db

from ledger.db.session import SessionFactory, engine
from ledger.services.reconciliation import ReconciliationReport, reconcile

SEED_SQL = """
SET session_replication_role = replica;
TRUNCATE entries, transfers, idempotency_keys, accounts, api_clients RESTART IDENTITY CASCADE;
INSERT INTO api_clients (name, api_key_hash) VALUES ('recon', 'recon');
INSERT INTO accounts (client_id, currency, allow_negative) VALUES (NULL, 'USD', true);
INSERT INTO accounts (client_id, currency)
    SELECT 1, 'USD' FROM generate_series(1, __ACCOUNTS__);
INSERT INTO transfers (client_id, idempotency_key, kind)
    SELECT 1, 'recon-' || g, 'transfer' FROM generate_series(1, __TRANSFERS__) AS g;
INSERT INTO audit_log (client_id, action, transfer_id, idempotency_key)
    SELECT client_id, 'transfer', id, idempotency_key FROM transfers;
INSERT INTO entries (transfer_id, account_id, amount, currency, balance_after)
    SELECT transfer_id, account_id, amount, 'USD',
           SUM(amount) OVER (PARTITION BY account_id ORDER BY transfer_id)
    FROM (
        SELECT id AS transfer_id, 1 AS account_id, -((id % 97) + 1) AS amount FROM transfers
        UNION ALL
        SELECT id, 2 + (id % __ACCOUNTS__), (id % 97) + 1 FROM transfers
    ) s
    ORDER BY account_id, transfer_id;
UPDATE accounts SET balance = s.total
    FROM (SELECT account_id, SUM(amount) AS total FROM entries GROUP BY account_id) s
    WHERE accounts.id = s.account_id;
SET session_replication_role = DEFAULT;
ANALYZE;
"""

# (name, SQL that corrupts the data, SQL that restores it)
SCENARIOS = [
    (
        "account balance +1",
        "UPDATE accounts SET balance = balance + 1 WHERE id = 5",
        "UPDATE accounts SET balance = balance - 1 WHERE id = 5",
    ),
    (
        "entry balance_after +5",
        "UPDATE entries SET balance_after = balance_after + 5 WHERE id = 1000",
        "UPDATE entries SET balance_after = balance_after - 5 WHERE id = 1000",
    ),
    (
        "entry amount +1",
        "UPDATE entries SET amount = amount + 1 WHERE id = 1000",
        "UPDATE entries SET amount = amount - 1 WHERE id = 1000",
    ),
]


async def timed_run() -> ReconciliationReport:
    async with SessionFactory() as session:
        return await reconcile(session)


async def mutate(conn: asyncpg.Connection, sql: str) -> None:
    await conn.execute("SET session_replication_role = replica")
    await conn.execute(sql)
    await conn.execute("SET session_replication_role = DEFAULT")


async def main(transfers: int, accounts: int, runs: int) -> None:
    assert_local_db()
    conn = await asyncpg.connect(DSN)
    try:
        await conn.execute(
            SEED_SQL.replace("__TRANSFERS__", str(transfers)).replace("__ACCOUNTS__", str(accounts))
        )

        await timed_run()  # warm-up (cache, plans)
        durations: list[float] = []
        for i in range(runs):
            report = await timed_run()
            durations.append(report.duration_seconds)
            print(
                f"run {i + 1}: {report.duration_seconds:.2f} s, ok={report.ok}, "
                f"accounts={report.accounts_checked}, transfers={report.transfers_checked}, "
                f"entries={report.entries_checked}"
            )
        print(f"median: {statistics.median(durations):.2f} s over {runs} runs\n")

        for name, apply_sql, revert_sql in SCENARIOS:
            await mutate(conn, apply_sql)
            report = await timed_run()
            flagged = {c.name: c.violations for c in report.checks if c.violations}
            print(
                f"corruption '{name}': detected={not report.ok}, "
                f"{report.duration_seconds:.2f} s, flagged={flagged}"
            )
            await mutate(conn, revert_sql)

        clean = await timed_run()
        print(f"\nafter restoring the data: ok={clean.ok}")
    finally:
        await conn.close()
        await engine.dispose()


if __name__ == "__main__":
    n_transfers = int(sys.argv[1]) if len(sys.argv) > 1 else 500_000
    n_accounts = int(sys.argv[2]) if len(sys.argv) > 2 else 1000
    n_runs = int(sys.argv[3]) if len(sys.argv) > 3 else 3
    if n_transfers < 1000 or n_accounts < 4:
        raise SystemExit("need at least 1000 transfers and 4 accounts")
    asyncio.run(main(n_transfers, n_accounts, n_runs))
