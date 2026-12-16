"""Where does the time of a request go under contention? Uses the server's own metrics.

Usage (server running with one worker, metrics enabled and no METRICS_TOKEN):
  uv run python bench/lock_wait_demo.py [clients=20] [requests_per_client=100] [base_url]

Two scenarios, closed loop through HTTP, every client on its own connection:
  disjoint: each client moves money between its own two accounts
  hot:      all clients debit the same account (every transfer locks it)
For each scenario the script reads /metrics before and after and reports the lock wait
(ledger_lock_wait_seconds, operation=transfer) next to the server-side request duration
(POST /v1/transfers) and the latency the client measured. The server keeps at most
pool size + overflow connections (20 by default), so keep clients <= 20 unless you want
connection waits in the picture: they are part of the request time but not of the lock wait.

The accounts get their balances inserted directly: the data is not consistent for
reconciliation, and the next benchmark run wipes it.
WARNING: wipes the database from DATABASE_URL (local databases only).
"""

import asyncio
import statistics
import sys
import time
from dataclasses import dataclass

import asyncpg
import httpx
from _common import DSN, assert_local_db, reset_database
from prometheus_client.parser import text_string_to_metric_families

from ledger.security import generate_api_key, hash_api_key

FUND = 10**12
AMOUNT = 1


@dataclass
class Hist:
    count: float
    total: float
    buckets: dict[float, float]  # upper bound -> cumulative count


def read_hist(text: str, name: str, labels: dict[str, str]) -> Hist:
    count = total = 0.0
    buckets: dict[float, float] = {}
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            if any(sample.labels.get(key) != value for key, value in labels.items()):
                continue
            if sample.name == f"{name}_count":
                count = sample.value
            elif sample.name == f"{name}_sum":
                total = sample.value
            elif sample.name == f"{name}_bucket":
                buckets[float(sample.labels["le"])] = sample.value
    return Hist(count, total, buckets)


def subtract(after: Hist, before: Hist) -> Hist:
    return Hist(
        after.count - before.count,
        after.total - before.total,
        {le: after.buckets[le] - before.buckets.get(le, 0.0) for le in after.buckets},
    )


def quantile(hist: Hist, q: float) -> float:
    """Like PromQL histogram_quantile: linear interpolation inside the bucket (seconds)."""
    if hist.count <= 0:
        return float("nan")
    rank = q * hist.count
    previous_bound, previous_count = 0.0, 0.0
    for bound in sorted(hist.buckets):
        cumulative = hist.buckets[bound]
        if cumulative >= rank:
            if bound == float("inf"):
                return previous_bound
            span = cumulative - previous_count
            if span <= 0:
                return bound
            return previous_bound + (bound - previous_bound) * (rank - previous_count) / span
        previous_bound, previous_count = bound, cumulative
    return previous_bound


async def prepare(clients: int, hot: bool) -> tuple[str, list[tuple[int, int]]]:
    api_key = generate_api_key()
    conn = await asyncpg.connect(DSN)
    try:
        await reset_database(conn)
        client_id = await conn.fetchval(
            "INSERT INTO api_clients (name, api_key_hash) VALUES ('lock-wait', $1) RETURNING id",
            hash_api_key(api_key),
        )

        async def account(balance: int) -> int:
            value = await conn.fetchval(
                "INSERT INTO accounts (client_id, currency, balance) "
                "VALUES ($1, 'USD', $2) RETURNING id",
                client_id,
                balance,
            )
            return int(value)

        shared = await account(FUND) if hot else None
        pairs: list[tuple[int, int]] = []
        for _ in range(clients):
            source = shared if shared is not None else await account(FUND)
            pairs.append((source, await account(0)))
    finally:
        await conn.close()
    return api_key, pairs


async def run_scenario(
    name: str, base_url: str, api_key: str, pairs: list[tuple[int, int]], requests: int
) -> None:
    auth = {"Authorization": f"Bearer {api_key}"}
    limits = httpx.Limits(max_connections=len(pairs) + 5)
    async with httpx.AsyncClient(base_url=base_url, timeout=60, limits=limits) as client:
        try:
            first = await client.get("/metrics")
        except httpx.HTTPError as exc:
            raise SystemExit(f"cannot reach {base_url}: start the server first ({exc})") from exc
        if first.status_code != 200:
            raise SystemExit("/metrics is not available (disabled or protected by a token)")

        latencies: list[float] = []
        errors = 0
        barrier = asyncio.Barrier(len(pairs))

        async def worker(i: int, source: int, destination: int) -> None:
            nonlocal errors
            await barrier.wait()
            for n in range(requests):
                started = time.perf_counter()
                response = await client.post(
                    "/v1/transfers",
                    json={
                        "from_account_id": source,
                        "to_account_id": destination,
                        "amount": AMOUNT,
                    },
                    headers={**auth, "Idempotency-Key": f"{name}-{i}-{n}"},
                )
                latencies.append(time.perf_counter() - started)
                errors += response.status_code != 201

        before_text = (await client.get("/metrics")).text
        started = time.perf_counter()
        await asyncio.gather(*(worker(i, s, d) for i, (s, d) in enumerate(pairs)))
        elapsed = time.perf_counter() - started
        after_text = (await client.get("/metrics")).text

    request_labels = {"method": "POST", "route": "/v1/transfers"}
    request = subtract(
        read_hist(after_text, "ledger_http_request_duration_seconds", request_labels),
        read_hist(before_text, "ledger_http_request_duration_seconds", request_labels),
    )
    lock_labels = {"operation": "transfer"}
    lock = subtract(
        read_hist(after_text, "ledger_lock_wait_seconds", lock_labels),
        read_hist(before_text, "ledger_lock_wait_seconds", lock_labels),
    )
    q = statistics.quantiles(latencies, n=100)
    print(f"\n{name}: {len(pairs)} clients x {requests} requests, errors: {errors}")
    print(f"  throughput: {len(latencies) / elapsed:.0f} req/s")
    print(
        f"  client latency: p50 {q[49] * 1000:.1f} ms, p95 {q[94] * 1000:.1f} ms, "
        f"p99 {q[98] * 1000:.1f} ms"
    )
    print(
        f"  server request duration: mean {request.total / request.count * 1000:.1f} ms, "
        f"p95 {quantile(request, 0.95) * 1000:.1f} ms (histogram estimate)"
    )
    print(
        f"  lock wait: mean {lock.total / lock.count * 1000:.1f} ms, "
        f"p95 {quantile(lock, 0.95) * 1000:.1f} ms (histogram estimate); "
        f"{lock.count:.0f} observations"
    )
    print(f"  lock wait share of the mean request time: {100 * lock.total / request.total:.0f}%")


async def main(clients: int, requests: int, base_url: str) -> None:
    assert_local_db()
    for name, hot in (("disjoint", False), ("hot", True)):
        api_key, pairs = await prepare(clients, hot)
        await run_scenario(name, base_url, api_key, pairs, requests)


if __name__ == "__main__":
    n_clients = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    n_requests = int(sys.argv[2]) if len(sys.argv) > 2 else 100
    url = sys.argv[3] if len(sys.argv) > 3 else "http://127.0.0.1:8000"
    if not 1 <= n_clients <= 80:
        raise SystemExit("clients must be between 1 and 80")
    asyncio.run(main(n_clients, n_requests, url))
