"""Prepare the data for the k6 load tests: one client, funded accounts, a JSON file for k6.

Usage: uv run python bench/k6_prepare.py [pairs=500] [targets=200]

Writes bench/k6/data.json (git-ignored: it contains an API key):
  pairs   - account pairs for the "uniform" scenario (each pair has its own two accounts)
  hot     - one source account and `targets` destination accounts for the "hot" scenario
The accounts are funded with real transfers from a system account, so the ledger stays
consistent and `uv run python -m ledger.cli reconcile` can be run after a load test.

WARNING: wipes the database from DATABASE_URL (local databases only).
"""

import asyncio
import json
import sys
import time
from pathlib import Path

import asyncpg
from _common import DSN, assert_local_db, reset_database

from ledger.db.session import SessionFactory, engine
from ledger.security import generate_api_key, hash_api_key
from ledger.services.reconciliation import reconcile
from ledger.services.transfers import transfer

OUT = Path(__file__).resolve().parent / "k6" / "data.json"
PAIR_FUND = 10**9
HOT_FUND = 10**12


async def create_accounts(conn: asyncpg.Connection, client_id: int, count: int) -> list[int]:
    rows = await conn.fetch(
        "INSERT INTO accounts (client_id, currency) "
        "SELECT $1::bigint, 'USD' FROM generate_series(1, $2::int) RETURNING id",
        client_id,
        count,
    )
    return sorted(int(row["id"]) for row in rows)


async def main(pairs: int, targets: int) -> None:
    assert_local_db()
    api_key = generate_api_key()
    conn = await asyncpg.connect(DSN)
    try:
        await reset_database(conn)
        client_id = int(
            await conn.fetchval(
                "INSERT INTO api_clients (name, api_key_hash) VALUES ('k6', $1) RETURNING id",
                hash_api_key(api_key),
            )
        )
        system_id = int(
            await conn.fetchval(
                "INSERT INTO accounts (client_id, currency, allow_negative) "
                "VALUES (NULL, 'USD', true) RETURNING id"
            )
        )
        ids = await create_accounts(conn, client_id, 2 * pairs + 1 + targets)
    finally:
        await conn.close()

    sources = ids[:pairs]
    destinations = ids[pairs : 2 * pairs]
    hot_source = ids[2 * pairs]
    hot_targets = ids[2 * pairs + 1 :]

    funding = [(account, PAIR_FUND) for account in sources] + [(hot_source, HOT_FUND)]
    started = time.perf_counter()
    for account, amount in funding:
        async with SessionFactory() as session:
            await transfer(
                session,
                client_id=client_id,
                idempotency_key=f"fund-{account}",
                from_account_id=system_id,
                to_account_id=account,
                amount=amount,
            )
    print(f"funded {len(funding)} accounts in {time.perf_counter() - started:.0f} s")

    data = {
        "api_key": api_key,
        "pairs": [[s, d] for s, d in zip(sources, destinations, strict=True)],
        "hot": {"source": hot_source, "targets": hot_targets},
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data), encoding="utf-8")

    async with SessionFactory() as session:
        report = await reconcile(session)
    await engine.dispose()
    print(f"wrote {OUT} ({pairs} pairs, 1 hot source, {targets} hot targets)")
    print(f"reconciliation of the prepared data: ok={report.ok}")


if __name__ == "__main__":
    n_pairs = int(sys.argv[1]) if len(sys.argv) > 1 else 500
    n_targets = int(sys.argv[2]) if len(sys.argv) > 2 else 200
    if n_pairs < 10 or n_targets < 10:
        raise SystemExit("need at least 10 pairs and 10 targets")
    asyncio.run(main(n_pairs, n_targets))
