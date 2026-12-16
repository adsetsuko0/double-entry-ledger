"""Server-side numbers of a load test, read from Prometheus.

Usage: uv run python bench/prom_report.py [--window 75] [--url http://127.0.0.1:9090]

Run it right after the load test; the window (seconds) must cover the test with a few
seconds to spare. Everything comes from the server's own metrics, so these numbers describe
what the service saw (the load generator reports its own, client-side numbers). Quantiles
are estimates interpolated inside histogram buckets and are coarse where the buckets are
wide; gauges are sampled at every scrape (5 s), so short peaks can be missed.
"""

import argparse
from typing import Any

import httpx

TRANSFERS = '{route="/v1/transfers"}'
TRANSFER_LOCK = '{operation="transfer"}'


def query(client: httpx.Client, expression: str) -> list[dict[str, Any]]:
    response = client.get("/api/v1/query", params={"query": expression})
    response.raise_for_status()
    body = response.json()
    if body.get("status") != "success":
        raise SystemExit(f"query failed: {expression}\n{body}")
    return list(body["data"]["result"])


def scalar(client: httpx.Client, expression: str) -> float | None:
    result = query(client, expression)
    if not result:
        return None
    value = float(result[0]["value"][1])
    return None if value != value else value  # NaN means "no data"


def ms(seconds: float | None) -> str:
    return "n/a" if seconds is None else f"{seconds * 1000:.1f} ms"


def count(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0f}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--window", type=int, default=90, help="seconds to look back")
    parser.add_argument("--url", default="http://127.0.0.1:9090")
    args = parser.parse_args()
    w = f"{args.window}s"

    with httpx.Client(base_url=args.url, timeout=10) as client:
        try:
            client.get("/-/ready").raise_for_status()
        except httpx.HTTPError as exc:
            raise SystemExit(f"Prometheus is not reachable at {args.url}: {exc}") from exc

        requests = scalar(client, f"sum(increase(ledger_http_requests_total{TRANSFERS}[{w}]))")
        by_status = query(
            client, f"sum by (status) (increase(ledger_http_requests_total{TRANSFERS}[{w}]))"
        )
        duration = f"ledger_http_request_duration_seconds_bucket{TRANSFERS}"
        mean_duration = scalar(
            client,
            f"sum(increase(ledger_http_request_duration_seconds_sum{TRANSFERS}[{w}])) / "
            f"sum(increase(ledger_http_request_duration_seconds_count{TRANSFERS}[{w}]))",
        )
        lock = f"ledger_lock_wait_seconds_bucket{TRANSFER_LOCK}"
        mean_lock = scalar(
            client,
            f"sum(increase(ledger_lock_wait_seconds_sum{TRANSFER_LOCK}[{w}])) / "
            f"sum(increase(ledger_lock_wait_seconds_count{TRANSFER_LOCK}[{w}]))",
        )
        rejected = query(client, f"sum by (code) (increase(ledger_rejected_requests_total[{w}]))")

        print(f"server-side numbers, last {args.window} s (POST /v1/transfers)")
        print(f"  requests: {count(requests)}")
        statuses = {r["metric"]["status"]: float(r["value"][1]) for r in by_status}
        status_summary = ", ".join(f"{k}: {v:.0f}" for k, v in sorted(statuses.items())) or "n/a"
        print("  by status: " + status_summary)
        print(f"  request duration: mean {ms(mean_duration)}", end="")
        for q in (0.5, 0.95, 0.99):
            value = scalar(
                client,
                f"histogram_quantile({q}, sum by (le) (increase({duration}[{w}])))",
            )
            print(f", p{int(q * 100)} {ms(value)}", end="")
        print(" (quantiles are histogram estimates)")
        print(f"  account lock wait: mean {ms(mean_lock)}", end="")
        for q in (0.95, 0.99):
            value = scalar(client, f"histogram_quantile({q}, sum by (le) (increase({lock}[{w}])))")
            print(f", p{int(q * 100)} {ms(value)}", end="")
        print()
        peak = scalar(client, f"max_over_time(ledger_db_pool_checked_out[{w}])")
        capacity = scalar(client, "ledger_db_pool_capacity")
        in_progress = scalar(client, f"max_over_time(ledger_http_requests_in_progress[{w}])")
        print(f"  database pool: peak checked out {count(peak)} of {count(capacity)}")
        print(f"  requests in progress: peak {count(in_progress)}")
        codes = {r["metric"]["code"]: float(r["value"][1]) for r in rejected}
        rejection_summary = ", ".join(f"{k}: {v:.0f}" for k, v in sorted(codes.items())) or "none"
        print("  rejections: " + rejection_summary)


if __name__ == "__main__":
    main()
