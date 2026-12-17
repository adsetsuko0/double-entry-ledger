"""Mutation check: break the code in controlled ways and see which tests fail.

Usage: uv run python bench/mutation_check.py [service|api]

Refuses to run if a target file has uncommitted changes. Every original file is
restored after each mutant and again on exit (also on Ctrl+C); confirm with
`git status` afterwards. Each run uses a fresh Hypothesis database.
"""

import os
import subprocess  # noqa: S404
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

TRANSFERS = Path("src/ledger/services/transfers.py")
ACCOUNTS = Path("src/ledger/services/accounts.py")
QUERIES = Path("src/ledger/services/queries.py")
REVERSALS = Path("src/ledger/services/reversals.py")
SCHEMAS = Path("src/ledger/api/schemas.py")
STATEMENTS = Path("src/ledger/services/statements.py")
HOLDS_API = Path("src/ledger/api/holds.py")


@dataclass(frozen=True)
class Mutation:
    name: str
    path: Path
    old: str
    new: str


SERVICE_TESTS = [
    "tests/test_transfers_service.py",
    "tests/test_concurrency.py",
    "tests/test_properties.py",
]
SERVICE_MUTATIONS = [
    Mutation("remove FOR UPDATE", TRANSFERS, "ORDER BY id FOR UPDATE", "ORDER BY id"),
    Mutation(
        "remove ORDER BY id",
        TRANSFERS,
        "WHERE id IN (:a, :b) ORDER BY id FOR UPDATE",
        "WHERE id IN (:a, :b) FOR UPDATE",
    ),
    Mutation(
        "skip currency check", TRANSFERS, "if source.currency != target.currency:", "if False:"
    ),
    Mutation("off-by-one in funds check", TRANSFERS, "available < amount", "available <= amount"),
    Mutation(
        "wrong balance_after for the sender",
        TRANSFERS,
        "from_balance=from_balance,",
        "from_balance=from_balance + amount,",
    ),
]

API_TESTS = [
    "tests/test_api.py",
    "tests/test_api_bola.py",
    "tests/test_statements.py",
    "tests/test_api_holds.py",
]
API_MUTATIONS = [
    Mutation(
        "any client can read any account",
        ACCOUNTS,
        "WHERE id = :id AND client_id = :client_id",
        "WHERE id = :id",
    ),
    Mutation(
        "ownership check of transfer accounts always passes",
        ACCOUNTS,
        "WHERE id IN :ids AND client_id = :client_id",
        "WHERE id IN :ids",
    ),
    Mutation(
        "any client can read any transfer",
        QUERIES,
        "WHERE id = :id AND client_id = :client_id",
        "WHERE id = :id",
    ),
    Mutation(
        "any client can reverse any transfer",
        REVERSALS,
        "if original is None or int(original.client_id) != client_id:",
        "if original is None:",
    ),
    Mutation(
        "request bodies accept unknown fields",
        SCHEMAS,
        'ConfigDict(extra="forbid")',
        "ConfigDict()",
    ),
    Mutation(
        "statement does not check account ownership",
        STATEMENTS,
        "await ensure_owned(session, client_id, [account_id])",
        "pass",
    ),
    Mutation(
        "statement shows the entries of every other account",
        STATEMENTS,
        "WHERE e.account_id = :account_id",
        "WHERE e.account_id <> :account_id",
    ),
    Mutation(
        "cursor boundary repeats the last entry of the previous page",
        STATEMENTS,
        "AND e.id < :cursor_id",
        "AND e.id <= :cursor_id",
    ),
    Mutation(
        "account list leaks accounts of other clients",
        ACCOUNTS,
        "client_id = :client_id AND id > :cursor_id",
        "client_id >= :client_id AND id > :cursor_id",
    ),
    Mutation(
        "any client can read any hold",
        QUERIES,
        "WHERE client_id = :client_id AND id = :id",
        "WHERE client_id <= :client_id AND id = :id",
    ),
    Mutation(
        "hold creation skips the ownership check",
        HOLDS_API,
        "await ensure_owned(session, client_id, accounts)",
        "pass",
    ),
]

OBSERVABILITY = Path("src/ledger/api/observability.py")
METRICS = Path("src/ledger/metrics.py")
API_ERRORS = Path("src/ledger/api/errors.py")
RATELIMIT = Path("src/ledger/ratelimit.py")
DEPS = Path("src/ledger/api/deps.py")


LIMIT_TESTS = ["tests/test_ratelimit.py"]
LIMIT_MUTATIONS = [
    Mutation("the limiter never denies", RATELIMIT, "if tokens >= 1.0:", "if True:"),
    Mutation(
        "the bucket is never capped",
        RATELIMIT,
        "min(float(self.burst), tokens + (now - last) * self.rate)",
        "tokens + (now - last) * self.rate",
    ),
    Mutation(
        "refill is twice as fast",
        RATELIMIT,
        "(now - last) * self.rate)",
        "(now - last) * self.rate * 2)",
    ),
    Mutation(
        "Retry-After is always zero",
        API_ERRORS,
        "max(1, math.ceil(error.retry_after))",
        "0",
    ),
    Mutation("the dependency ignores the limiter", DEPS, "if limiter is not None:", "if False:"),
]


OBS_TESTS = ["tests/test_observability.py"]
OBS_MUTATIONS = [
    Mutation(
        "route label is the raw path",
        OBSERVABILITY,
        'return path if isinstance(path, str) else "unmatched"',
        'return str(scope.get("path", "unmatched"))',
    ),
    Mutation(
        "log context is not cleared between requests",
        OBSERVABILITY,
        "structlog.contextvars.clear_contextvars()",
        "pass",
    ),
    Mutation(
        "metrics endpoint ignores the token",
        OBSERVABILITY,
        "if token is not None:",
        "if False:",
    ),
    Mutation("rejections are not counted", API_ERRORS, "REJECTIONS.labels(code).inc()", "pass"),
    Mutation(
        "lock wait is not observed",
        METRICS,
        "LOCK_WAIT.labels(operation).observe(time.perf_counter() - started)",
        "pass",
    ),
]

SUITES = {
    "service": (SERVICE_TESTS, SERVICE_MUTATIONS),
    "api": (API_TESTS, API_MUTATIONS),
    "obs": (OBS_TESTS, OBS_MUTATIONS),
    "limits": (LIMIT_TESTS, LIMIT_MUTATIONS),
}


def run_tests(tests: list[str]) -> tuple[int, list[str]]:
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
                    *tests,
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
    suite = sys.argv[1] if len(sys.argv) > 1 else "service"
    if suite not in SUITES:
        raise SystemExit("suite must be 'service', 'api', 'obs' or 'limits'")
    tests, mutations = SUITES[suite]

    targets = sorted({m.path for m in mutations})
    status = subprocess.run(  # noqa: S603
        ["git", "status", "--porcelain", "--", *map(str, targets)],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    if status.strip():
        raise SystemExit(f"uncommitted changes in the target files:\n{status}")

    originals = {path: path.read_bytes() for path in targets}
    for mutation in mutations:
        source = originals[mutation.path].decode("utf-8")
        if source.count(mutation.old) != 1:
            raise SystemExit(
                f"mutation '{mutation.name}': pattern not found exactly once in {mutation.path}"
            )

    print("baseline run (no mutation)...", flush=True)
    code, failed = run_tests(tests)
    if code != 0:
        raise SystemExit(f"baseline fails, fix the tests first: {failed}")
    print("baseline: all tests pass\n", flush=True)

    results: list[tuple[str, str]] = []
    try:
        for mutation in mutations:
            print(f"mutation: {mutation.name}...", flush=True)
            source = originals[mutation.path].decode("utf-8")
            mutation.path.write_bytes(source.replace(mutation.old, mutation.new, 1).encode("utf-8"))
            try:
                code, failed = run_tests(tests)
            finally:
                mutation.path.write_bytes(originals[mutation.path])
            if code == 0:
                verdict = "SURVIVED (all tests passed)"
            elif code in (1, -1):
                verdict = f"KILLED by {len(failed)} test(s): " + "; ".join(failed[:6])
            else:
                verdict = f"ERROR (pytest exit code {code}), inspect manually"
            results.append((mutation.name, verdict))
            print(f"  -> {verdict}\n", flush=True)
    finally:
        for path, content in originals.items():
            path.write_bytes(content)

    killed = sum(1 for _, verdict in results if verdict.startswith("KILLED"))
    print(f"=== summary ({suite}): {killed} of {len(results)} killed ===")
    for name, verdict in results:
        print(f"{name}: {verdict}")
    print("\nThe original files were restored; run `git status` to confirm.")


if __name__ == "__main__":
    main()
