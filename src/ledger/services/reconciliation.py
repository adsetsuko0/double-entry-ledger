"""Invariant checks over the whole ledger (the seed of stage 4 reconciliation)."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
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
