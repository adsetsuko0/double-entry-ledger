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


## 2. Write path with integrity triggers

- Command: `uv run python bench/write_path_baseline.py 2000`
- Commit: `f8494fe`
- Change vs baseline: immutability triggers (BEFORE UPDATE/DELETE/TRUNCATE) and a deferred constraint trigger checking that entries of a transfer sum to zero.
- Run 1: throughput = 150 tx/s, p50 = 6.35 ms, p95 = 8.99 ms, p99 = 11.12 ms
- Run 2: throughput = 144 tx/s, p50 = 6.58 ms, p95 = 9.37 ms, p99 = 11.99 ms
- Run 3: throughput = 155 tx/s, p50 = 6.16 ms, p95 = 8.64 ms, p99 = 11.20 ms
- Median: throughput = 150 tx/s, p50 = 6.35 ms, p95 = 8.99 ms, p99 = 11.20 ms
- Delta vs section 1: throughput +8.70%, p95 -7.32% (-0.71 ms)
- Notes: sequential, one connection. The zero-sum trigger runs once per entry (two per transfer) at COMMIT.


## 3. Currency consistency constraint

**Change:** Added a composite foreign key to ensure that each entry's currency matches the currency of its account.

**Benchmark:** 3 runs, 2,000 transactions per run.

### Results

- Run 1: 154 tx/s, p50 6.06 ms, p95 9.58 ms, p99 13.88 ms
- Run 2: 154 tx/s, p50 5.95 ms, p95 8.86 ms, p99 14.58 ms
- Run 3: 149 tx/s, p50 6.18 ms, p95 9.69 ms, p99 16.21 ms

**Median:**
- Throughput: 154 tx/s
- p50: 6.06 ms
- p95: 9.58 ms
- p99: 14.58 ms

### Delta vs. section 1 (initial baseline)

- Throughput: +11.59%
- p50: -11.66%
- p95: -1.24%
- p99: +14.62%

### Delta vs. section 2 (integrity triggers)

- Throughput: +2.67%
- p50: -4.57%
- p95: +6.67%
- p99: +30.18%

### Notes

The currency consistency constraint adds a database-level guarantee that an entry cannot reference an account with a different currency.

Throughput and median latency remain close to the previous benchmark. However, p95 and especially p99 latency are higher than in section 2. These results alone do not establish that the constraint caused the increase; benchmark variability and system load may also affect tail latency.


## 4. Account statement query on 1M entries (EXPLAIN ANALYZE)

- Data: 500k transfers, 1M entries, one account with 500k entries (`bench/seed_entries.sql`).
- Query plan script: `bench/explain_statement.sql`.

### Results

- A. First page (account_id index): 0.148 ms. `Index Scan Backward` using `entries_pkey`; 49 rows removed by filter.
- B. OFFSET 400000: 286.405 ms. `Index Scan Backward` using `entries_pkey`; 400,050 rows scanned, 400,049 removed by filter.
- C. Keyset `id < 200000` (account_id index): 0.125 ms. `Index Scan Backward` using `entries_pkey`; 50 rows removed by filter.
- D. Keyset without account_id index: 0.084 ms. PostgreSQL still used `Index Scan Backward` on `entries_pkey`; 50 rows removed by filter. No sequential scan occurred.

### Conclusion

The OFFSET query becomes significantly more expensive on deep pages because PostgreSQL must walk through and discard a large number of rows before returning the requested page.

Keyset pagination using an indexed ID boundary avoids this large scan and keeps execution time low in this test.

Dropping the account_id index did not cause a sequential scan: PostgreSQL used the primary key index and applied `account_id` as a filter. This is possible because the keyset condition restricts the ID range.

The results demonstrate the importance of query shape and index selection. They do not prove that the account_id index is unnecessary for all statement queries, especially when querying older ranges or accounts with different data distributions.
