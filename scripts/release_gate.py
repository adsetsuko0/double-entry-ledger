"""Run all checks required before releasing the Ledger project."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

CHECKS: list[tuple[str, list[str]]] = [
    ("Tests", ["uv", "run", "pytest"]),
    ("Ruff", ["uv", "run", "ruff", "check", "."]),
    ("Pyright", ["uv", "run", "pyright"]),
    ("Build", ["uv", "build"]),
]


def run_check(name: str, command: list[str]) -> bool:
    """Run one release check and report its result."""
    print(f"\n{'=' * 60}")
    print(f"Running: {name}")
    print(f"Command: {' '.join(command)}")
    print("=" * 60, flush=True)

    result = subprocess.run(command, cwd=ROOT, check=False)  # noqa: S603

    if result.returncode == 0:
        print(f"\n[PASS] {name}")
        return True

    print(f"\n[FAIL] {name} (exit code {result.returncode})")
    return False


def main() -> int:
    """Run all release checks."""
    print("Ledger Release Gate")
    print(f"Project directory: {ROOT}")

    failed: list[str] = []

    for name, command in CHECKS:
        if not run_check(name, command):
            failed.append(name)

    print(f"\n{'=' * 60}")
    print("RELEASE GATE SUMMARY")
    print("=" * 60)

    if failed:
        print("FAILED checks:")
        for name in failed:
            print(f"  - {name}")

        print("\nRelease gate: FAILED")
        return 1

    print("All checks passed.")
    print("Release gate: PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
