"""Command line tools. Usage: uv run python -m ledger.cli reconcile [--samples N]"""

from __future__ import annotations

import argparse
import asyncio

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ledger.db.session import SessionFactory, engine
from ledger.services.reconciliation import ReconciliationReport, reconcile


def format_report(report: ReconciliationReport) -> str:
    lines = [
        f"accounts: {report.accounts_checked}, transfers: {report.transfers_checked}, "
        f"entries: {report.entries_checked}",
        f"checked on one snapshot in {report.duration_seconds:.2f} s",
    ]
    for check in report.checks:
        status = "ok" if check.violations == 0 else f"FAILED ({check.violations})"
        lines.append(f"[{status}] {check.name}: {check.description}")
        lines.extend(f"    {sample}" for sample in check.samples)
    lines.append("RECONCILIATION OK" if report.ok else "RECONCILIATION FAILED")
    return "\n".join(lines)


async def run_reconciliation(
    factory: async_sessionmaker[AsyncSession], sample_limit: int = 10
) -> int:
    """Print the report and return the process exit code (0 = consistent)."""
    async with factory() as session:
        report = await reconcile(session, sample_limit=sample_limit)
    print(format_report(report))
    return 0 if report.ok else 1


async def _run(sample_limit: int) -> int:
    try:
        return await run_reconciliation(SessionFactory, sample_limit)
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="ledger")
    subcommands = parser.add_subparsers(dest="command", required=True)
    reconcile_parser = subcommands.add_parser("reconcile", help="check the ledger invariants")
    reconcile_parser.add_argument("--samples", type=int, default=10)
    args = parser.parse_args(argv)
    raise SystemExit(asyncio.run(_run(int(args.samples))))


if __name__ == "__main__":
    main()
