"""Mutation check: break the transfer service in controlled ways and see which tests fail.

Usage: uv run python bench/mutation_check.py

Refuses to run if the target file has uncommitted changes. The original file is
always restored (also on Ctrl+C); confirm with `git status` afterwards.
Each run uses a fresh Hypothesis database so earlier mutants do not help later ones.
"""

import os
import subprocess  # noqa: S404
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

TARGET = Path("src/ledger/services/transfers.py")
TESTS = [
    "tests/test_transfers_service.py",
    "tests/test_concurrency.py",
    "tests/test_properties.py",
]


@dataclass(frozen=True)
class Mutation:
    name: str
    old: str
    new: str


MUTATIONS = [
    Mutation(
        "remove FOR UPDATE",
        '"WHERE id IN (:a, :b) ORDER BY id FOR UPDATE"',
        '"WHERE id IN (:a, :b) ORDER BY id"',
    ),
    Mutation(
        "remove ORDER BY id",
        '"WHERE id IN (:a, :b) ORDER BY id FOR UPDATE"',
        '"WHERE id IN (:a, :b) FOR UPDATE"',
    ),
    Mutation(
        "skip currency check",
        "if source.currency != target.currency:",
        "if False:",
    ),
    Mutation(
        "off-by-one in funds check",
        "source.balance < amount",
        "source.balance <= amount",
    ),
    Mutation(
        "wrong balance_after for the sender",
        "from_balance=from_balance,",
        "from_balance=from_balance + amount,",
    ),
]


def run_tests() -> tuple[int, list[str]]:
    with tempfile.TemporaryDirectory() as storage:
        env = {
            **os.environ,
            "HYPOTHESIS_STORAGE_DIRECTORY": storage,
            "PARALLEL_TIMEOUT": "60",
            "PYTHONIOENCODING": "utf-8",
        }
        try:
            proc = subprocess.run(  # noqa: S603
                [
                    sys.executable,
                    "-m",
                    "pytest",
                    *TESTS,
                    "-q",
                    "-rf",
                    "--no-header",
                    "-p",
                    "no:cacheprovider",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=900,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return -1, ["(whole run timed out after 900 s)"]
    failed = [
        line.removeprefix("FAILED ").split(" - ")[0].strip()
        for line in proc.stdout.splitlines()
        if line.startswith("FAILED ")
    ]
    return proc.returncode, failed


def main() -> None:
    status = subprocess.run(  # noqa: S603
        ["git", "status", "--porcelain", "--", str(TARGET)],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    if status.strip():
        raise SystemExit(f"{TARGET} has uncommitted changes; commit or stash them first")

    original = TARGET.read_bytes()
    source = original.decode("utf-8")
    for mutation in MUTATIONS:
        if source.count(mutation.old) != 1:
            raise SystemExit(f"mutation '{mutation.name}': pattern not found exactly once")

    print("baseline run (no mutation)...", flush=True)
    code, failed = run_tests()
    if code != 0:
        raise SystemExit(f"baseline fails, fix the tests first: {failed}")
    print("baseline: all tests pass\n", flush=True)

    results: list[tuple[str, str]] = []
    try:
        for mutation in MUTATIONS:
            print(f"mutation: {mutation.name}...", flush=True)
            mutated = source.replace(mutation.old, mutation.new, 1)
            TARGET.write_bytes(mutated.encode("utf-8"))
            code, failed = run_tests()
            if code == 0:
                verdict = "SURVIVED (all tests passed)"
            elif code == 1 or code == -1:
                verdict = f"KILLED by {len(failed)} test(s): " + "; ".join(failed[:6])
            else:
                verdict = f"ERROR (pytest exit code {code}), inspect manually"
            results.append((mutation.name, verdict))
            print(f"  -> {verdict}\n", flush=True)
    finally:
        TARGET.write_bytes(original)

    print("=== summary ===")
    for name, verdict in results:
        print(f"{name}: {verdict}")
    print("\nThe original file was restored; run `git status` to confirm.")


if __name__ == "__main__":
    main()
