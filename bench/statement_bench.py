"""Statement queries on a large ledger: the index check and pagination depth through HTTP.

Usage: uv run python bench/statement_bench.py [transfers=500000] [accounts=10000] [base_url]
Start the server first, with one worker: uv run uvicorn ledger.main:app --port 8000

Synthetic data, generated with triggers disabled (the balances are NOT consistent, so
reconciliation would fail on it; the next benchmark run wipes it anyway):
  account 1 = system account, account 2 = "big" (20% of the transfers),
  accounts 3.. = regular accounts that share the rest evenly.
Every transfer moves money from the system account to one of them (2 entries each).

Part 1: EXPLAIN (ANALYZE, BUFFERS) of the statement query with and without the
        (account_id, id) index on entries (dropped inside a transaction that is rolled back).
Part 2: the whole statement of the big account through HTTP (page latency by depth, and the
        pages must match the database exactly), then first pages of random regular accounts.

WARNING: wipes the database from DATABASE_URL (local databases only).
"""

import asyncio
import random
import re
import statistics
import sys
import time
from datetime import datetime
from typing import Any

import asyncpg
import httpx
from _common import DSN, assert_local_db, report, reset_database
from sqlalchemy import text

from ledger.db.session import SessionFactory, engine
from ledger.security import generate_api_key, hash_api_key
from ledger.services.statements import build_statement_query

INDEX = "entries_account_id_id_idx"
BIG = 2
FIRST_REGULAR = 3
PAGE_LIMIT = 200

SEED_SQL = """
SET session_replication_role = replica;
INSERT INTO accounts (client_id, currency, allow_negative) VALUES (NULL, 'USD', true);
INSERT INTO accounts (client_id, currency) VALUES (__CLIENT__, 'USD');
INSERT INTO accounts (client_id, currency)
    SELECT __CLIENT__, 'USD' FROM generate_series(1, __ACCOUNTS__);
INSERT INTO transfers (client_id, idempotency_key, kind, created_at)
    SELECT __CLIENT__, 'seed-' || g, 'transfer',
           timestamptz '2026-01-01 00:00:00+00' + g * interval '1 second'
    FROM generate_series(1, __TRANSFERS__) AS g;
INSERT INTO entries (transfer_id, account_id, amount, currency, balance_after, created_at)
    SELECT transfer_id, account_id, amount, 'USD', 0, created_at
    FROM (
        SELECT t.id AS transfer_id, 1 AS account_id, -((t.id % 97) + 1) AS amount, t.created_at
        FROM transfers t
        UNION ALL
        SELECT t.id,
               CASE WHEN t.id % 5 = 0 THEN 2 ELSE 3 + ((t.id / 5) % __ACCOUNTS__) END,
               (t.id % 97) + 1,
               t.created_at
        FROM transfers t
    ) s
    ORDER BY transfer_id, account_id;
SET session_replication_role = DEFAULT;
ANALYZE;
"""


def percentile(values: list[float], q: int) -> float:
    return statistics.quantiles(values, n=100)[q - 1] * 1000


async def seed(transfers: int, accounts: int) -> tuple[str, dict[str, int]]:
    assert_local_db()
    api_key = generate_api_key()
    conn = await asyncpg.connect(DSN)
    try:
        await reset_database(conn)
        client_id = await conn.fetchval(
            "INSERT INTO api_clients (name, api_key_hash) VALUES ('statements', $1) RETURNING id",
            hash_api_key(api_key),
        )
        started = time.perf_counter()
        await conn.execute(
            SEED_SQL.replace("__CLIENT__", str(client_id))
            .replace("__ACCOUNTS__", str(accounts))
            .replace("__TRANSFERS__", str(transfers))
        )
        print(f"seeded in {time.perf_counter() - started:.0f} s")
        row = await conn.fetchrow(
            "SELECT (SELECT count(*) FROM entries) AS entries, "
            "(SELECT count(*) FROM entries WHERE account_id = $1) AS big, "
            "(SELECT min(c) FROM (SELECT count(*) AS c FROM entries WHERE account_id >= $2 "
            " GROUP BY account_id) x) AS regular_min, "
            "(SELECT max(c) FROM (SELECT count(*) AS c FROM entries WHERE account_id >= $2 "
            " GROUP BY account_id) x) AS regular_max",
            BIG,
            FIRST_REGULAR,
        )
    finally:
        await conn.close()
    if row is None:
        raise RuntimeError("failed to retrieve benchmark account")
    return api_key, {key: int(value) for key, value in row.items()}


def inline(sql: str, params: dict[str, Any]) -> str:
    """Put the values into the statement text, so EXPLAIN sees plain literals."""

    def literal(match: re.Match[str]) -> str:
        value = params[match.group(1)]
        if isinstance(value, datetime):
            return f"'{value.isoformat()}'::timestamptz"
        if isinstance(value, str):
            return "'" + value.replace("'", "''") + "'"
        return str(value)

    return re.sub(r":(\w+)", literal, sql)


async def explain(sql: str, params: dict[str, Any], drop_index: bool) -> tuple[float, list[str]]:
    async with SessionFactory() as session:
        if drop_index:
            await session.execute(text(f"DROP INDEX {INDEX}"))  # undone by the rollback below
        lines: list[str] = []
        for _ in range(2):  # the second run is warm
            result = await session.execute(
                text("EXPLAIN (ANALYZE, BUFFERS) " + inline(sql, params))
            )
            lines = [str(line) for line in result.scalars()]
        await session.rollback()
    match = re.search(r"Execution Time: ([\d.]+) ms", "\n".join(lines))
    if match is None:
        raise RuntimeError(f"EXPLAIN ANALYZE did not report execution time: {lines}")
    return float(match.group(1)), [line.strip() for line in lines if "Scan" in line]


async def explain_part() -> None:
    cases = [
        ("regular account (about 40 entries), first page", FIRST_REGULAR, None),
        ("big account (100k entries), first page", BIG, None),
        ("big account, keyset page in the middle (id < 500000)", BIG, 500_000),
    ]
    for title, account_id, cursor_id in cases:
        sql, params = build_statement_query(
            account_id=account_id,
            fetch_limit=51,
            cursor_id=cursor_id,
            kind=None,
            created_from=None,
            created_to=None,
        )
        print(f"\n{title}:")
        for drop_index in (False, True):
            millis, scans = await explain(sql, params, drop_index)
            label = "without the index" if drop_index else "with the index   "
            print(f"  {label}: {millis:.3f} ms  <- {'; '.join(scans)}")


async def walk_big_account(client: httpx.AsyncClient, auth: dict[str, str]) -> None:
    ids: list[int] = []
    latencies: list[float] = []
    cursor: str | None = None
    while True:
        params: dict[str, Any] = {"limit": PAGE_LIMIT}
        if cursor is not None:
            params["cursor"] = cursor
        started = time.perf_counter()
        response = await client.get(f"/v1/accounts/{BIG}/entries", params=params, headers=auth)
        latencies.append(time.perf_counter() - started)
        response.raise_for_status()
        body = response.json()
        ids.extend(item["id"] for item in body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            break

    conn = await asyncpg.connect(DSN)
    try:
        rows = await conn.fetch(
            "SELECT id FROM entries WHERE account_id = $1 ORDER BY id DESC",
            BIG,
        )
    finally:
        await conn.close()
    expected = [int(row["id"]) for row in rows]

    pages = len(latencies)
    window = min(20, pages // 3)
    first = statistics.median(latencies[:window]) * 1000
    middle_start = pages // 2 - window // 2
    middle = statistics.median(latencies[middle_start : middle_start + window]) * 1000
    last = statistics.median(latencies[-window:]) * 1000
    print(f"\nwhole statement of the big account, {PAGE_LIMIT} entries per page:")
    print(
        f"  pages: {pages}, entries: {len(ids)}, ids match the database exactly: {ids == expected}"
    )
    print(
        f"  all pages: p50 {percentile(latencies, 50):.2f} ms, "
        f"p95 {percentile(latencies, 95):.2f} ms, "
        f"p99 {percentile(latencies, 99):.2f} ms"
    )
    print(
        f"  median of {window} pages: first {first:.2f} ms, "
        f"middle {middle:.2f} ms, last {last:.2f} ms"
    )


async def regular_first_pages(
    client: httpx.AsyncClient, auth: dict[str, str], accounts: int, requests: int
) -> None:
    rnd = random.Random(1)  # noqa: S311
    latencies: list[float] = []
    wrong = 0
    started = time.perf_counter()
    for _ in range(requests):
        account_id = rnd.randint(FIRST_REGULAR, FIRST_REGULAR + accounts - 1)
        t0 = time.perf_counter()
        response = await client.get(
            f"/v1/accounts/{account_id}/entries", params={"limit": 50}, headers=auth
        )
        latencies.append(time.perf_counter() - t0)
        wrong += response.status_code != 200
    print(f"\nfirst page (50) of {requests} random regular accounts:")
    report(requests, time.perf_counter() - started, latencies)
    print(f"responses with an unexpected status: {wrong}")


async def main(transfers: int, accounts: int, base_url: str) -> None:
    api_key, counts = await seed(transfers, accounts)
    print(
        f"entries: {counts['entries']}, big account: {counts['big']}, "
        f"regular accounts: {counts['regular_min']}-{counts['regular_max']} entries each"
    )
    await explain_part()

    auth = {"Authorization": f"Bearer {api_key}"}
    async with httpx.AsyncClient(base_url=base_url, timeout=60) as client:
        try:
            await client.get("/health")
        except httpx.HTTPError as exc:
            raise SystemExit(f"cannot reach {base_url}: start the server first ({exc})") from exc
        await walk_big_account(client, auth)
        await regular_first_pages(client, auth, accounts, 2000)
    await engine.dispose()


if __name__ == "__main__":
    n_transfers = int(sys.argv[1]) if len(sys.argv) > 1 else 500_000
    n_accounts = int(sys.argv[2]) if len(sys.argv) > 2 else 10_000
    url = sys.argv[3] if len(sys.argv) > 3 else "http://127.0.0.1:8000"
    if n_transfers < 10_000 or n_accounts < 10:
        raise SystemExit("need at least 10000 transfers and 10 accounts")
    asyncio.run(main(n_transfers, n_accounts, url))
