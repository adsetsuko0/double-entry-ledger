# Benchmarks

Rules: every measurement has a baseline ("before"), the command that produced it,
and the commit hash. Each benchmark is run 3 times, and the median is reported.
All runs use the same machine and environment, so relative changes are the primary
comparison metric.

## Environment

- CPU: AMD Ryzen 7 7445HS w/ Radeon 740M Graphics (12 logical processors)
- RAM: 16,387,219,456 bytes (approximately 16 GB)
- OS: Windows (host)
- Docker: Docker Desktop (WSL2 backend)
- PostgreSQL: 16.14 (Debian 16.14-1), 64-bit
- Python: 3.12.16

## 1. Write path baseline (raw SQL, no triggers)

- Command: `uv run python bench/write_path_baseline.py 2000`
- Commit: `c2120db`
- Run 1: throughput = 138 tx/s, p50 = 6.86 ms, p95 = 9.70 ms, p99 = 12.72 ms
- Run 2: throughput = 138 tx/s, p50 = 6.77 ms, p95 = 9.91 ms, p99 = 13.29 ms
- Run 3: throughput = 139 tx/s, p50 = 6.89 ms, p95 = 9.51 ms, p99 = 12.14 ms
- Median: throughput = 138 tx/s, p50 = 6.86 ms, p95 = 9.70 ms, p99 = 12.72 ms
- Notes: schema has CHECK, UNIQUE, and FK constraints, plus two indexes on
  `entries`. This is the baseline ("before") for the triggers introduced on day 3.
