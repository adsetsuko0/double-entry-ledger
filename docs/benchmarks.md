# Database Benchmarks

This document records database write-path and query-performance benchmarks for the Ledger project.

## Environment

- CPU: AMD Ryzen 7 7445HS (12 logical processors)
- RAM: approximately 16 GB
- Host: Windows with Docker Desktop (WSL2)
- PostgreSQL: 16.14
- Python: 3.12.16

Results are specific to this environment. They should be treated as comparative measurements, not universal performance guarantees.

## 1. Initial write-path baseline

**Commit:** `a8d1923`

Sequential write-path benchmark using `bench/write_path_baseline.py`.

- Transactions per run: 2,000
- Runs: 3

### Results

- Run 1: 138 tx/s, p50 6.86 ms, p95 9.70 ms, p99 12.72 ms
- Run 2: 138 tx/s, p50 6.77 ms, p95 9.91 ms, p99 13.29 ms
- Run 3: 139 tx/s, p50 6.89 ms, p95 9.51 ms, p99 12.14 ms

**Median:**
- Throughput: 138 tx/s
- p50: 6.86 ms
- p95: 9.70 ms
- p99: 12.72 ms

### Notes

This is the initial sequential write-path baseline.

The benchmark measures end-to-end database transaction latency, including driver communication and transaction commit. It does not measure pure PostgreSQL execution time.

The benchmark uses a single connection and sequential transactions. It does not measure concurrent throughput or contention.

## 2. Write path with database integrity triggers

**Commit:** `a637ba9`

The write path includes database triggers enforcing:

- Entry immutability: UPDATE, DELETE and TRUNCATE are rejected.
- Double-entry balance: entries belonging to one transfer must sum to zero per currency.

Benchmark: `bench/write_path_baseline.py`.

- Transactions per run: 2,000
- Runs: 3

### Results

- Run 1: 150 tx/s, p50 6.35 ms, p95 8.99 ms, p99 11.12 ms
- Run 2: 144 tx/s, p50 6.58 ms, p95 9.37 ms, p99 11.99 ms
- Run 3: 155 tx/s, p50 6.16 ms, p95 8.64 ms, p99 11.20 ms

**Median:**
- Throughput: 150 tx/s
- p50: 6.35 ms
- p95: 8.99 ms
- p99: 11.20 ms

### Delta vs. section 1

- Throughput: +8.70%
- p50: -7.43%
- p95: -7.32%
- p99: -11.95%

### Notes

- Interpretation: the +8.70% throughput is within run-to-run noise (runs span
  144-155 tx/s, about 7% of the median). The result shows no measurable trigger
  overhead on this sequential workload; it does not mean triggers speed up writes.
  Each transaction is likely dominated by commit latency (~6 ms), which hides
  microsecond-scale trigger work.

The benchmark does not establish that triggers improve write performance. It shows that their overhead was not distinguishable from run-to-run variation in this sequential workload.

## 3. Currency consistency constraint

**Commit:** `2747233`

Added a composite foreign key to ensure that each entry's currency matches the currency of its account.

Benchmark: `bench/write_path_baseline.py`.

- Transactions per run: 2,000
- Runs: 3

### Results

- Run 1: 154 tx/s, p50 6.06 ms, p95 9.58 ms, p99 13.88 ms
- Run 2: 154 tx/s, p50 5.95 ms, p95 8.86 ms, p99 14.58 ms
- Run 3: 149 tx/s, p50 6.18 ms, p95 9.69 ms, p99 16.21 ms

**Median:**
- Throughput: 154 tx/s
- p50: 6.06 ms
- p95: 9.58 ms
- p99: 14.58 ms

### Delta vs. section 1

- Throughput: +11.59%
- p50: -11.66%
- p95: -1.24%
- p99: +14.62%

### Delta vs. section 2

- Throughput: +2.67%
- p50: -4.57%
- p95: +6.56%
- p99: +30.18%

### Notes

The composite foreign key adds a database-level guarantee that an entry cannot reference an account with a different currency.

Throughput and median latency remain close to the previous measurements. However, p95 and p99 latency are higher than in section 2.

These measurements alone do not establish that the constraint caused the increase. Benchmark variability and system load may also affect tail latency.

## 4. Account statement query on 1M entries (EXPLAIN ANALYZE)

**Data setup:** `bench/seed_entries.sql`

- 500k transfers
- 1M entries
- Account 2 owns 500k entries (50% of all entries)

**Query plan script:** `bench/explain_statement.sql`

The script runs four query-plan experiments using `EXPLAIN (ANALYZE, BUFFERS)`.

### Results

Two executions of the same EXPLAIN ANALYZE script produced the following results.

**Run 1:**

- A. First page: 0.148 ms
- B. OFFSET 400000: 286.405 ms
- C. Keyset `id < 200000`: 0.125 ms
- D. Keyset after dropping `entries_account_id_id_idx`: 0.084 ms

**Run 2:**

- A. First page: 0.174 ms
- B. OFFSET 400000: 255.551 ms
- C. Keyset `id < 200000`: 0.127 ms
- D. Keyset after dropping `entries_account_id_id_idx`: 0.073 ms

### Query plans

In the inspected plans, all four queries used:

`Index Scan Backward using entries_pkey`

The planner never chose `entries_account_id_id_idx`.

For the first run:

- A. First page: 49 rows removed by filter.
- B. OFFSET 400000: 400,050 rows scanned, 400,049 removed by filter.
- C. Keyset `id < 200000`: 50 rows removed by filter.
- D. Keyset without `entries_account_id_id_idx`: 50 rows removed by filter.

### Conclusion

The OFFSET query becomes significantly more expensive on deep pages because PostgreSQL must walk through and discard a large number of rows before returning the requested page.

Keyset pagination using an indexed ID boundary avoids this large scan and keeps execution time low in this test.

Dropping `entries_account_id_id_idx` did not change the selected scan type: PostgreSQL continued to use the primary key index, `entries_pkey`, and applied `account_id` as a filter.

- Index used in A, B, C and D: `entries_pkey` (the planner never chose
  `entries_account_id_id_idx`).
- Limitation: account 2 owns 50% of all entries, so the account_id index is not
  selective for it. This test compares OFFSET and keyset pagination; it does not
  measure the value of the (account_id, id) index. That needs many accounts with
  few entries each.

A more representative index-selectivity experiment should use many accounts with relatively few entries per account, for example 10,000 accounts with approximately 100 entries each.

This can be revisited when the account statement feature is implemented.
