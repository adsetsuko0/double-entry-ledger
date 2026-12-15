"""Command line tools.

Usage:
  uv run python -m ledger.cli reconcile [--samples N]
  uv run python -m ledger.cli create-client --name NAME
  uv run python -m ledger.cli fund --account-id ID --amount N
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ledger.db.session import SessionFactory, engine
from ledger.domain.errors import LedgerError
from ledger.services.clients import create_client
from ledger.services.funding import fund_account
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


async def run_create_client(factory: async_sessionmaker[AsyncSession], name: str) -> int:
    async with factory() as session:
        try:
            client_id, api_key = await create_client(session, name=name)
        except ValueError as exc:
            print(f"error: {exc}")
            return 1

    print(f"client id: {client_id}")
    print(f"api key: {api_key}")
    print("Store the key now: it is shown only once and cannot be recovered.")
    return 0


async def run_fund(factory: async_sessionmaker[AsyncSession], account_id: int, amount: int) -> int:
    async with factory() as session:
        try:
            result = await fund_account(session, account_id=account_id, amount=amount)
        except LedgerError as exc:
            print(f"error: {exc.message}")
            return 1

    print(f"funded account {account_id} with {amount}; balance is now {result.to_balance}")
    return 0


async def _run(args: argparse.Namespace) -> int:
    try:
        if args.command == "reconcile":
            return await run_reconciliation(SessionFactory, int(args.samples))

        if args.command == "create-client":
            return await run_create_client(SessionFactory, str(args.name))

        if args.command == "export-openapi":
            return run_export_openapi(str(args.out))

        return await run_fund(
            SessionFactory,
            int(args.account_id),
            int(args.amount),
        )
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="ledger")
    subcommands = parser.add_subparsers(dest="command", required=True)

    reconcile_parser = subcommands.add_parser("reconcile", help="check the ledger invariants")
    reconcile_parser.add_argument("--samples", type=int, default=10)

    client_parser = subcommands.add_parser("create-client", help="create an API client and key")
    client_parser.add_argument("--name", required=True)

    fund_parser = subcommands.add_parser("fund", help="credit an account from a system account")
    fund_parser.add_argument("--account-id", type=int, required=True)
    fund_parser.add_argument("--amount", type=int, required=True)

    export_parser = subcommands.add_parser("export-openapi", help="write the OpenAPI schema")
    export_parser.add_argument("--out", default="docs/openapi.json")

    raise SystemExit(asyncio.run(_run(parser.parse_args(argv))))


def run_export_openapi(path: str) -> int:
    from ledger.main import app  # imported here: the other commands do not need the web app

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(app.openapi(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    main()
