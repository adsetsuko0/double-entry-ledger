"""Compare three concurrency-control strategies for a transfer.

Usage (defaults run the full matrix, about 20 minutes):
  uv run python bench/strategies_bench.py
  uv run python bench/strategies_bench.py --strategies pessimistic --scenarios disjoint \
      --clients 1 --runs 1 --duration 3 --warmup 1

Strategies: pessimistic (SELECT FOR UPDATE), optimistic (compare-and-set on the
balance), serializable (SERIALIZABLE isolation with retry on 40001).
Scenarios: disjoint (each client has its own two accounts), hot (all clients debit
one system account), opposite (random transfers between 4 shared accounts).

Closed loop: every client runs transfers back to back on its own connection until
the end of the window. Runs are interleaved (strategies alternate inside each
scenario and client count) so that machine drift does not favour one strategy.
Results are appended to bench/results/strategies.jsonl, one JSON object per run.

WARNING: wipes all tables of the database from DATABASE_URL (local databases only).
"""

import argparse
import asyncio
import json
import random
import statistics
import subprocess  # noqa: S404
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import asyncpg
from _common import DSN, assert_local_db, reset_database


def append_result(path: Path, result: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(result) + "\n")


INITIAL = 1_000_000_000
AMOUNT = 1
MAX_ATTEMPTS = 100
UPDATE_SQL = "UPDATE accounts SET balance = balance + $1 WHERE id = $2 RETURNING balance"


class Conflict(Exception):
    """Optimistic check failed: another transaction changed a row we had read."""


RETRYABLE = (
    Conflict,
    asyncpg.exceptions.SerializationError,
    asyncpg.exceptions.DeadlockDetectedError,
)

Strategy = Callable[[Any, int, str, int, int], Awaitable[None]]
Picker = Callable[[int, random.Random], tuple[int, int]]


async def write_transfer(
    conn: Any, client_id: int, key: str, src: int, dst: int, after: dict[int, int]
) -> None:
    transfer_id = await conn.fetchval(
        "INSERT INTO transfers (client_id, idempotency_key, kind) "
        "VALUES ($1, $2, 'transfer') RETURNING id",
        client_id,
        key,
    )
    await conn.execute(
        "INSERT INTO entries (transfer_id, account_id, amount, currency, balance_after) "
        "VALUES ($1, $2, $3, 'USD', $4), ($1, $5, $6, 'USD', $7)",
        transfer_id,
        src,
        -AMOUNT,
        after[src],
        dst,
        AMOUNT,
        after[dst],
    )


async def pessimistic(conn: Any, client_id: int, key: str, src: int, dst: int) -> None:
    first, second = sorted((src, dst))
    async with conn.transaction():
        await conn.fetch(
            "SELECT id, balance FROM accounts WHERE id IN ($1, $2) ORDER BY id FOR UPDATE",
            first,
            second,
        )
        after: dict[int, int] = {}
        for account, delta in sorted([(src, -AMOUNT), (dst, AMOUNT)]):
            after[account] = int(await conn.fetchval(UPDATE_SQL, delta, account))
        await write_transfer(conn, client_id, key, src, dst, after)


async def optimistic(conn: Any, client_id: int, key: str, src: int, dst: int) -> None:
    first, second = sorted((src, dst))
    async with conn.transaction():
        rows = await conn.fetch(
            "SELECT id, balance FROM accounts WHERE id IN ($1, $2) ORDER BY id", first, second
        )
        seen = {int(r["id"]): int(r["balance"]) for r in rows}
        after: dict[int, int] = {}
        for account, delta in sorted([(src, -AMOUNT), (dst, AMOUNT)]):
            value = await conn.fetchval(
                "UPDATE accounts SET balance = balance + $1 "
                "WHERE id = $2 AND balance = $3 RETURNING balance",
                delta,
                account,
                seen[account],
            )
            if value is None:
                raise Conflict
            after[account] = int(value)
        await write_transfer(conn, client_id, key, src, dst, after)


async def serializable(conn: Any, client_id: int, key: str, src: int, dst: int) -> None:
    first, second = sorted((src, dst))
    async with conn.transaction(isolation="serializable"):
        await conn.fetch(
            "SELECT id, balance FROM accounts WHERE id IN ($1, $2) ORDER BY id", first, second
        )
        after: dict[int, int] = {}
        for account, delta in sorted([(src, -AMOUNT), (dst, AMOUNT)]):
            after[account] = int(await conn.fetchval(UPDATE_SQL, delta, account))
        await write_transfer(conn, client_id, key, src, dst, after)


STRATEGIES: dict[str, Strategy] = {
    "pessimistic": pessimistic,
    "optimistic": optimistic,
    "serializable": serializable,
}


async def setup(conn: Any, scenario: str, clients: int) -> tuple[int, dict[int, int], Picker]:
    await reset_database(conn)
    client_id = int(
        await conn.fetchval(
            "INSERT INTO api_clients (name, api_key_hash) VALUES ('strat', 'strat') RETURNING id"
        )
    )
    initial: dict[int, int] = {}

    async def account(balance: int, *, system: bool = False) -> int:
        account_id = int(
            await conn.fetchval(
                "INSERT INTO accounts (client_id, currency, balance, allow_negative) "
                "VALUES ($1, 'USD', $2, $3) RETURNING id",
                None if system else client_id,
                balance,
                system,
            )
        )
        initial[account_id] = balance
        return account_id

    if scenario == "disjoint":
        pairs = [(await account(INITIAL), await account(INITIAL)) for _ in range(clients)]

        def picker(i: int, rnd: random.Random) -> tuple[int, int]:
            return pairs[i]

    elif scenario == "hot":
        system = await account(0, system=True)
        targets = [await account(0) for _ in range(clients)]

        def picker(i: int, rnd: random.Random) -> tuple[int, int]:
            return system, targets[i]

    elif scenario == "opposite":
        pool = [await account(INITIAL) for _ in range(4)]

        def picker(i: int, rnd: random.Random) -> tuple[int, int]:
            a, b = rnd.sample(pool, 2)
            return a, b

    else:
        raise SystemExit(f"unknown scenario {scenario!r}")
    return client_id, initial, picker


def create_latencies() -> list[float]:
    return []


def create_causes() -> Counter[str]:
    return Counter()


@dataclass
class ClientStats:
    latencies: list[float] = field(default_factory=create_latencies)
    window_retries: int = 0
    committed_total: int = 0
    gave_up: int = 0
    causes: Counter[str] = field(default_factory=create_causes)


async def client_loop(
    i: int,
    conn: Any,
    strategy: Strategy,
    client_id: int,
    picker: Picker,
    barrier: asyncio.Barrier,
    warmup_end: float,
    end: float,
    stats: ClientStats,
) -> None:
    rnd = random.Random(1000 + i)  # noqa: S311
    seq = 0
    await barrier.wait()
    while time.perf_counter() < end:
        src, dst = picker(i, rnd)
        seq += 1
        key = f"s-{i}-{seq}"
        started = time.perf_counter()
        causes: list[str] = []
        for attempt in range(MAX_ATTEMPTS):
            try:
                await strategy(conn, client_id, key, src, dst)
            except RETRYABLE as exc:
                causes.append(type(exc).__name__)
                await asyncio.sleep(rnd.uniform(0, min(0.02, 0.0005 * 2 ** min(attempt, 6))))
                continue
            finished = time.perf_counter()
            stats.committed_total += 1
            if warmup_end <= finished <= end:
                stats.latencies.append(finished - started)
                stats.window_retries += len(causes)
                stats.causes.update(causes)
            break
        else:
            if time.perf_counter() >= warmup_end:
                stats.gave_up += 1


async def check_invariants(conn: Any, initial: dict[int, int], committed: int) -> list[str]:
    rows = await conn.fetch(
        "SELECT a.id, a.balance, COALESCE(SUM(e.amount), 0) AS entries_sum "
        "FROM accounts a LEFT JOIN entries e ON e.account_id = a.id GROUP BY a.id, a.balance"
    )
    problems: list[str] = []
    total = 0
    for row in rows:
        account_id = int(row["id"])
        balance = int(row["balance"])
        total += balance
        expected = initial[account_id] + int(row["entries_sum"])
        if balance != expected:
            problems.append(f"account {account_id}: balance {balance}, expected {expected}")
    if total != sum(initial.values()):
        problems.append(f"sum of balances {total}, expected {sum(initial.values())}")
    transfers = int(await conn.fetchval("SELECT count(*) FROM transfers"))
    if transfers != committed:
        problems.append(f"{transfers} transfers in the database, {committed} committed")
    return problems


def percentile_ms(latencies: list[float], q: int) -> float | None:
    if len(latencies) < 2:
        return None
    return round(statistics.quantiles(latencies, n=100)[q - 1] * 1000, 2)


async def run_once(
    strategy_name: str, scenario: str, clients: int, duration: float, warmup: float
) -> dict[str, Any]:
    strategy = STRATEGIES[strategy_name]
    stats: list[ClientStats] = [ClientStats() for _ in range(clients)]

    control = await asyncpg.connect(DSN)
    conns: list[Any] = []

    try:
        client_id, initial, picker = await setup(control, scenario, clients)
        conns = [await asyncpg.connect(DSN) for _ in range(clients)]
        barrier = asyncio.Barrier(clients)

        start = time.perf_counter()
        warmup_end = start + warmup
        end = warmup_end + duration

        await asyncio.gather(
            *(
                client_loop(
                    i,
                    conns[i],
                    strategy,
                    client_id,
                    picker,
                    barrier,
                    warmup_end,
                    end,
                    stats[i],
                )
                for i in range(clients)
            )
        )

        problems = await check_invariants(control, initial, sum(s.committed_total for s in stats))
    finally:
        for conn in conns:
            await conn.close()
        await control.close()

    latencies: list[float] = []
    causes: Counter[str] = Counter()

    for stat in stats:
        latencies.extend(stat.latencies)
        causes.update(stat.causes)

    committed = len(latencies)

    return {
        "strategy": strategy_name,
        "scenario": scenario,
        "clients": clients,
        "duration_s": duration,
        "committed": committed,
        "throughput": round(committed / duration, 1),
        "p50_ms": percentile_ms(latencies, 50),
        "p95_ms": percentile_ms(latencies, 95),
        "p99_ms": percentile_ms(latencies, 99),
        "retries_per_transfer": round(sum(s.window_retries for s in stats) / max(committed, 1), 3),
        "retry_causes": dict(causes),
        "gave_up": sum(s.gave_up for s in stats),
        "invariants_ok": not problems,
        "problems": problems[:3],
    }


def git_state() -> tuple[str, bool]:
    commit = subprocess.run(  # noqa: S603
        ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    dirty = subprocess.run(  # noqa: S603
        [  # noqa: S607
            "git",
            "status",
            "--porcelain",
            "--untracked-files=no",
            "--",
            ".",
            ":(exclude)bench/results",
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    return commit, bool(dirty)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--strategies", default="pessimistic,optimistic,serializable")
    parser.add_argument("--scenarios", default="disjoint,hot,opposite")
    parser.add_argument("--clients", default="1,10,50")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--duration", type=float, default=10)
    parser.add_argument("--warmup", type=float, default=2)
    parser.add_argument("--out", default="bench/results/strategies.jsonl")
    args = parser.parse_args()

    assert_local_db()
    strategies = args.strategies.split(",")
    scenarios = args.scenarios.split(",")
    levels = [int(x) for x in args.clients.split(",")]
    if max(levels) > 150:
        raise SystemExit("more than 150 clients exceeds the configured max_connections")

    commit, dirty = git_state()
    if dirty:
        print("WARNING: tracked files have uncommitted changes; the commit hash is not exact")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    total = args.runs * len(scenarios) * len(levels) * len(strategies)
    print(f"{total} runs, about {total * (args.duration + args.warmup + 2) / 60:.0f} minutes")
    done = 0
    for run in range(1, args.runs + 1):
        for scenario in scenarios:
            for clients in levels:
                for name in strategies:
                    result = await run_once(name, scenario, clients, args.duration, args.warmup)
                    result.update({"run": run, "commit": commit, "dirty": dirty})
                    await asyncio.to_thread(append_result, out, result)
                    done += 1
                    print(
                        f"[{done}/{total}] run {run} {scenario:<8} clients={clients:<3} "
                        f"{name:<12} {result['throughput']:>8} tx/s  p95={result['p95_ms']} ms  "
                        f"retries/transfer={result['retries_per_transfer']}  "
                        f"gave_up={result['gave_up']}  invariants_ok={result['invariants_ok']}",
                        flush=True,
                    )


if __name__ == "__main__":
    asyncio.run(main())
