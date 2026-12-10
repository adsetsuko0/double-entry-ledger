"""Summarize bench/results/strategies.jsonl: medians over runs per scenario/clients/strategy.

Usage: uv run python bench/summarize_strategies.py [--commit <hash>]
Prints a Markdown table ready to paste into docs/benchmarks.md.
"""

import argparse
import json
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any

ORDER = {"pessimistic": 0, "optimistic": 1, "serializable": 2}


def median(values: list[float | None]) -> float | None:
    present = [v for v in values if v is not None]
    return round(statistics.median(present), 2) if present else None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--file", default="bench/results/strategies.jsonl")
    parser.add_argument("--commit", default=None)
    args = parser.parse_args()

    groups: dict[tuple[str, int, str], list[dict[str, Any]]] = defaultdict(list)
    for line in Path(args.file).read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if args.commit and row["commit"] != args.commit:
            continue
        groups[(row["scenario"], row["clients"], row["strategy"])].append(row)

    print(
        "| scenario | clients | strategy | tx/s median (min-max) | p50 ms | p95 ms | p99 ms "
        "| retries/transfer | gave up | invariants |"
    )
    print("|---|---:|---|---|---:|---:|---:|---:|---:|---|")
    for (scenario, clients, strategy), rows in sorted(
        groups.items(), key=lambda kv: (kv[0][0], kv[0][1], ORDER[kv[0][2]])
    ):
        throughputs = [r["throughput"] for r in rows]
        ok = sum(1 for r in rows if r["invariants_ok"])
        print(
            f"| {scenario} | {clients} | {strategy} "
            f"| {median(throughputs)} ({min(throughputs)}-{max(throughputs)}) "
            f"| {median([r['p50_ms'] for r in rows])} "
            f"| {median([r['p95_ms'] for r in rows])} "
            f"| {median([r['p99_ms'] for r in rows])} "
            f"| {median([r['retries_per_transfer'] for r in rows])} "
            f"| {sum(r['gave_up'] for r in rows)} "
            f"| {ok}/{len(rows)} ok |"
        )


if __name__ == "__main__":
    main()
