"""Invariant checks over the whole ledger.

`check_invariants` is the quick check used by the tests. `reconcile` is the full
report used by the CLI: every check runs against one consistent snapshot.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(frozen=True)
class BalanceDiscrepancy:
    account_id: int
    balance: int
    entries_sum: int


async def find_balance_discrepancies(session: AsyncSession) -> list[BalanceDiscrepancy]:
    """Accounts whose stored balance differs from the sum of their entries."""
    rows = (
        await session.execute(
            text(
                "SELECT a.id, a.balance, COALESCE(SUM(e.amount), 0) AS entries_sum "
                "FROM accounts a LEFT JOIN entries e ON e.account_id = a.id "
                "GROUP BY a.id, a.balance "
                "HAVING a.balance <> COALESCE(SUM(e.amount), 0) "
                "ORDER BY a.id"
            )
        )
    ).all()
    return [BalanceDiscrepancy(int(r[0]), int(r[1]), int(r[2])) for r in rows]


async def total_balance(session: AsyncSession) -> int:
    value = (
        await session.execute(text("SELECT COALESCE(SUM(balance), 0) FROM accounts"))
    ).scalar_one()
    return int(value)


async def check_invariants(session: AsyncSession) -> list[str]:
    """Return human-readable violations; an empty list means the ledger is consistent."""
    violations: list[str] = []

    for d in await find_balance_discrepancies(session):
        violations.append(
            f"account {d.account_id}: balance {d.balance} != sum of entries {d.entries_sum}"
        )

    total = await total_balance(session)
    if total != 0:
        violations.append(f"sum of all balances is {total}, expected 0")

    negative = (
        await session.execute(
            text("SELECT id FROM accounts WHERE balance < 0 AND NOT allow_negative")
        )
    ).scalars()
    violations.extend(f"regular account {account_id} is negative" for account_id in negative)

    unbalanced = (
        await session.execute(
            text(
                "SELECT transfer_id, currency, SUM(amount) FROM entries "
                "GROUP BY transfer_id, currency HAVING SUM(amount) <> 0"
            )
        )
    ).all()
    violations.extend(
        f"transfer {r[0]} does not sum to zero in {r[1]} (sum {r[2]})" for r in unbalanced
    )

    return violations


# ------------------------------------------------------------------ full report


@dataclass(frozen=True)
class CheckResult:
    name: str
    description: str
    violations: int
    samples: list[str]


@dataclass(frozen=True)
class ReconciliationReport:
    accounts_checked: int
    transfers_checked: int
    entries_checked: int
    checks: list[CheckResult]
    duration_seconds: float

    @property
    def ok(self) -> bool:
        return all(check.violations == 0 for check in self.checks)


@dataclass(frozen=True)
class CheckDefinition:
    name: str
    description: str
    sql: str
    describe: Callable[[Row[Any]], str]


# Every query returns the offending rows (at most :limit) and, in the column
# "total", the number of all offending rows (count(*) OVER () runs before LIMIT).
CHECKS = [
    CheckDefinition(
        "balance_matches_entries",
        "every account balance equals the sum of its entries",
        """
        SELECT a.id, a.balance, COALESCE(SUM(e.amount), 0) AS entries_sum,
               count(*) OVER () AS total
        FROM accounts a LEFT JOIN entries e ON e.account_id = a.id
        GROUP BY a.id, a.balance
        HAVING a.balance <> COALESCE(SUM(e.amount), 0)
        ORDER BY a.id
        LIMIT :limit
        """,
        lambda r: f"account {r.id}: balance {r.balance}, sum of entries {r.entries_sum}",
    ),
    CheckDefinition(
        "balance_after_is_running_sum",
        "balance_after of every entry equals the running sum of the account's entries",
        """
        SELECT id, account_id, balance_after, running, count(*) OVER () AS total
        FROM (
            SELECT id, account_id, balance_after,
                   SUM(amount) OVER (PARTITION BY account_id ORDER BY id) AS running
            FROM entries
        ) s
        WHERE balance_after <> running
        ORDER BY id
        LIMIT :limit
        """,
        lambda r: (
            f"entry {r.id} (account {r.account_id}): balance_after {r.balance_after}, "
            f"running sum {r.running}"
        ),
    ),
    CheckDefinition(
        "transfers_sum_to_zero",
        "the entries of every transfer sum to zero in each currency",
        """
        SELECT transfer_id, currency, total_amount, count(*) OVER () AS total
        FROM (
            SELECT transfer_id, currency, SUM(amount) AS total_amount
            FROM entries
            GROUP BY transfer_id, currency
            HAVING SUM(amount) <> 0
        ) x
        ORDER BY transfer_id
        LIMIT :limit
        """,
        lambda r: f"transfer {r.transfer_id}: entries sum to {r.total_amount} in {r.currency}",
    ),
    CheckDefinition(
        "regular_accounts_non_negative",
        "no regular account has a negative balance",
        """
        SELECT id, balance, count(*) OVER () AS total
        FROM accounts
        WHERE balance < 0 AND NOT allow_negative
        ORDER BY id
        LIMIT :limit
        """,
        lambda r: f"account {r.id}: balance {r.balance}",
    ),
    CheckDefinition(
        "reversals_mirror_original",
        "every reversal cancels its original transfer account by account",
        """
        SELECT reversal_id, account_id, net, count(*) OVER () AS total
        FROM (
            SELECT r.id AS reversal_id, e.account_id, SUM(e.amount) AS net
            FROM transfers r
            JOIN entries e ON e.transfer_id IN (r.id, r.reverses_transfer_id)
            WHERE r.kind = 'reversal'
            GROUP BY r.id, e.account_id
            HAVING SUM(e.amount) <> 0
        ) x
        ORDER BY reversal_id
        LIMIT :limit
        """,
        lambda r: f"reversal {r.reversal_id}: account {r.account_id} nets to {r.net}",
    ),
    CheckDefinition(
        "transfers_have_entries",
        "every transfer, reversal and capture has at least one entry",
        """
        SELECT t.id, t.kind, count(*) OVER () AS total
        FROM transfers t LEFT JOIN entries e ON e.transfer_id = t.id
        WHERE t.kind IN ('transfer', 'reversal', 'capture') AND e.id IS NULL
        ORDER BY t.id
        LIMIT :limit
        """,
        lambda r: f"transfer {r.id} ({r.kind}) has no entries",
    ),
    CheckDefinition(
        "audit_matches_transfers",
        "every transfer has a matching audit entry",
        """
        SELECT t.id, count(*) OVER () AS total
        FROM transfers t LEFT JOIN audit_log a ON a.transfer_id = t.id
        WHERE a.id IS NULL
           OR a.client_id <> t.client_id
           OR a.idempotency_key <> t.idempotency_key
           OR a.action <> t.kind
        ORDER BY t.id
        LIMIT :limit
        """,
        lambda r: f"transfer {r.id}: audit entry missing or inconsistent",
    ),
    CheckDefinition(
        "held_matches_active_holds",
        "the held amount of every account equals the sum of its active holds",
        """
        SELECT a.id, a.held, COALESCE(h.active_total, 0) AS active_total,
               count(*) OVER () AS total
        FROM accounts a
        LEFT JOIN (
            SELECT source_account_id, SUM(amount) AS active_total
            FROM holds WHERE status = 'active' GROUP BY source_account_id
        ) h ON h.source_account_id = a.id
        WHERE a.held <> COALESCE(h.active_total, 0)
        ORDER BY a.id
        LIMIT :limit
        """,
        lambda r: f"account {r.id}: held {r.held}, sum of active holds {r.active_total}",
    ),
    CheckDefinition(
        "available_balance_non_negative",
        "no regular account has a negative available balance (balance minus held)",
        """
        SELECT id, balance, held, count(*) OVER () AS total
        FROM accounts
        WHERE NOT allow_negative AND balance - held < 0
        ORDER BY id
        LIMIT :limit
        """,
        lambda r: f"account {r.id}: balance {r.balance}, held {r.held}",
    ),
    CheckDefinition(
        "captured_holds_match_entries",
        "every captured hold moved exactly its amount from source to destination",
        """
        SELECT h.id, count(*) OVER () AS total
        FROM holds h
        WHERE h.status = 'captured' AND (
            (SELECT count(*) FROM entries e WHERE e.transfer_id = h.settle_transfer_id) <> 2
            OR NOT EXISTS (
                SELECT 1 FROM entries e
                WHERE e.transfer_id = h.settle_transfer_id
                  AND e.account_id = h.source_account_id AND e.amount = -h.amount)
            OR NOT EXISTS (
                SELECT 1 FROM entries e
                WHERE e.transfer_id = h.settle_transfer_id
                  AND e.account_id = h.destination_account_id AND e.amount = h.amount)
        )
        ORDER BY h.id
        LIMIT :limit
        """,
        lambda r: f"captured hold {r.id}: its entries do not match the hold",
    ),
    CheckDefinition(
        "hold_and_void_have_no_entries",
        "hold and void transfers do not move money",
        """
        SELECT t.id, t.kind, count(*) OVER () AS total
        FROM transfers t
        WHERE t.kind IN ('hold', 'void')
          AND EXISTS (SELECT 1 FROM entries e WHERE e.transfer_id = t.id)
        ORDER BY t.id
        LIMIT :limit
        """,
        lambda r: f"transfer {r.id} ({r.kind}) has entries but must not move money",
    ),
]

COUNTS_SQL = """
SELECT (SELECT count(*) FROM accounts),
       (SELECT count(*) FROM transfers),
       (SELECT count(*) FROM entries),
       COALESCE((SELECT SUM(balance) FROM accounts), 0)
"""


async def reconcile(session: AsyncSession, *, sample_limit: int = 10) -> ReconciliationReport:
    """Check the whole ledger against a single consistent snapshot.

    Call it on a session that has not run any statement yet: the first statement
    switches the transaction to REPEATABLE READ, READ ONLY, so all checks see the
    same state even while transfers are being committed.
    """
    started = time.perf_counter()
    await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))

    counts = (await session.execute(text(COUNTS_SQL))).one()
    accounts_checked = int(counts[0])
    transfers_checked = int(counts[1])
    entries_checked = int(counts[2])
    total = int(counts[3])

    checks: list[CheckResult] = []
    for definition in CHECKS:
        rows = (await session.execute(text(definition.sql), {"limit": sample_limit})).all()
        violations = int(rows[0].total) if rows else 0
        checks.append(
            CheckResult(
                definition.name,
                definition.description,
                violations,
                [definition.describe(row) for row in rows],
            )
        )
    checks.append(
        CheckResult(
            "total_balance_is_zero",
            "the sum of all balances is zero",
            0 if total == 0 else 1,
            [] if total == 0 else [f"sum of all balances is {total}"],
        )
    )

    await session.rollback()  # ends the read-only snapshot
    return ReconciliationReport(
        accounts_checked,
        transfers_checked,
        entries_checked,
        checks,
        time.perf_counter() - started,
    )
