# Database Benchmarks

This document records database write-path and query-performance benchmarks for the Ledger project.

## Environment

- CPU: AMD Ryzen 7 7445HS (12 logical processors)
- RAM: approximately 16 GB
- Host: Windows with Docker Desktop (WSL2)
- PostgreSQL: 16.14
- PostgreSQL max_connections: 200 (Docker Compose), 300 (Testcontainers)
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




## 5. Concurrent debits: naive vs ordered locking

- Command: `uv run python bench/race_demo.py <naive|locked> 50`
- Commit: `eda1741`
- Setup: 50 concurrent transfers of 100 from account A (initial balance: 2,500), all started together behind an `asyncio.Barrier`. A correct run completes exactly 25 transfers and rejects 25.

### Naive implementation

- Locking: none; balances are read and calculated in Python.
- Runs: 5, identical results in all runs.
- Accepted: 50; rejected: 0.
- Final balance of A: 2,400.
- Sum of entries for A: -5,000.
- Expected balance of A (initial balance + sum of entries): -2,500.
- Discrepancy between actual and expected balance: 4,900.
- Outgoing money recorded beyond the initial balance: 2,500.

### Locked implementation

- Locking: `SELECT ... ORDER BY id FOR UPDATE`.
- Runs: 5, identical results in all runs.
- Accepted: 25; rejected: 25.
- Final balance of A: 0.
- Expected balance of A: 0.
- Discrepancy: 0.
- Outgoing money recorded beyond the initial balance: 0.

### Notes

- The database CHECK constraint prevents negative account balances. Therefore, the naive implementation's failure mode is lost updates, not negative balances.
- The deferred zero-sum trigger does not detect this inconsistency: each individual transfer is balanced, but the account balance diverges from the sum of its entries.
- This demonstrates the need for reconciliation between account balances and ledger entries, planned for Stage 4.
- The naive race is reproducible deterministically in this test setup: the barrier makes all 50 tasks reach the concurrent transfer point before any of them proceeds to write. This is not an occurrence-rate measurement.
- Ordered row locking serializes access to the accounts and ensures that only transfers with sufficient available funds succeed.

## 6. Service layer vs raw SQL

- Service benchmark command: `uv run python bench/service_transfer.py 2000`
- Reference benchmark command: `uv run python bench/write_path_baseline.py 2000`
- Commit: `eda1741`
- Workload: 2,000 sequential transfers, one transfer at a time, with a new SQLAlchemy session per service-layer transfer.
- Both benchmarks use the same schema with immutability triggers and the composite currency foreign key.

### Service-layer results

| Run | Throughput | p50 | p95 | p99 |
|---|---:|---:|---:|---:|
| 1 | 106 tx/s | 8.64 ms | 13.57 ms | 18.60 ms |
| 2 | 104 tx/s | 8.82 ms | 13.83 ms | 17.86 ms |
| 3 | 99 tx/s | 9.42 ms | 14.37 ms | 18.85 ms |
| Median | 104 tx/s | 8.82 ms | 13.83 ms | 18.60 ms |

### Raw-SQL reference results

| Run | Throughput | p50 | p95 | p99 |
|---|---:|---:|---:|---:|
| 1 | 142 tx/s | 6.50 ms | 10.26 ms | 13.32 ms |
| 2 | 144 tx/s | 6.58 ms | 9.52 ms | 12.50 ms |
| 3 | 158 tx/s | 6.05 ms | 7.88 ms | 10.24 ms |
| Median | 144 tx/s | 6.50 ms | 9.52 ms | 12.50 ms |

### Service-layer overhead relative to raw SQL

- Throughput: -27.8%.
- p50 latency: +35.7%.
- p95 latency: +45.3%.
- p99 latency: +48.8%.

### Notes

- This comparison uses the same schema and benchmark session, making it more representative than comparisons with earlier baseline runs.
- The service layer adds a separate row-locking query (one additional database round trip), session and connection checkout, and SQLAlchemy overhead.
- These possible sources of overhead were not isolated through profiling, so their individual contributions are unknown.
- Raw-SQL throughput varied from 142 to 158 tx/s (approximately 11% relative to the median). The third run was noticeably faster than the first two.
- Despite this variation, the slowest raw-SQL run (142 tx/s) was faster than the fastest service-layer run (106 tx/s). The measured performance difference is consistent across the observed runs, although its exact magnitude should be interpreted with the benchmark variability in mind.
- This is a sequential benchmark, not a concurrent throughput test.

## 7. Test coverage

- Command: `uv run pytest --cov=ledger --cov-report=term-missing`
- Commit: `eda1741`
- Result: 44 tests passed in 12.33 seconds.
- Total line coverage: 89% (157 statements, 17 missed).

### Files with 100% coverage

- `src/ledger/services/transfers.py`
- `src/ledger/services/accounts.py`
- `src/ledger/domain/errors.py`
- `src/ledger/db/models.py`
- `src/ledger/api/errors.py`
- `src/ledger/main.py`

### Files not fully covered

- `src/ledger/config.py`: 0%.
- `src/ledger/db/session.py`: 0%.
- `src/ledger/__init__.py`: 50%.

### Notes

- The session and configuration modules are used by the benchmark scripts and are intended for the application runtime, but the current tests create their own database engine and do not directly exercise these modules.
- The remaining uncovered line in `ledger/__init__.py` belongs to the package initialization stub.
- Coverage measures executed lines; branch coverage is not enabled.
- The `bench/` directory is not included in the coverage measurement.



## 8. Concurrency test stability

- Command: `uv run pytest tests/test_concurrency.py --count=<N> -x -q` (pytest-repeat)
- Commit: `d95e065` (original measurements); diagnostic instrumentation committed separately.
- Suite: 6 concurrency tests (50 tests in the whole project, all passing).
- Session 1, `--count=10`: 60 passed (127.96 s).
- Session 2, `--count=50`: 300 passed (612.64 s).
- Session 3, `--count=50`: 248 passed, 1 failed, then stopped with
  `KeyboardInterrupt` (938.45 s); the run did not complete.
- Original total: 609 executions, 608 passed, 1 failed (0.16%).
- Original failure: `test_ring_of_transfers_does_not_deadlock[19-50]`,
  `TimeoutError` after the 120 s safety timeout. The test hung; no invariant
  was violated. Re-running that test alone passed 1 of 1, and with
  `--count=10` passed 10 of 10.
- Diagnostic instrumentation: added a watchdog that captures task stages,
  `pg_stat_activity`, blocked backends, and ungranted locks 10 seconds before
  the parallel-test timeout.
- Follow-up run: `PARALLEL_TIMEOUT=40 uv run pytest tests/test_concurrency.py --count=50 -x -q`:
  300 passed in 818.72 s (13:38). The hang was not reproduced, and the
  diagnostic snapshot was not triggered.
- Root cause: not identified. An infrastructure stall remains a possibility,
  but the available evidence does not establish its cause.
- Cumulative: 909 executions, 1 failure (0.11%). The follow-up run had
  300 successful executions, but this does not prove that the intermittent
  issue cannot recur.

## 9. Concurrent debits at 100 tasks: naive vs ordered locking

- Command: `uv run python bench/race_demo.py <naive|locked> 100`
- Commit: `d95e065`
- Setup: 100 concurrent transfers of 100 from account A (initial balance 5,000),
  started together behind an `asyncio.Barrier`. A correct run accepts exactly 50
  and rejects 50.
- Naive (5 runs, identical): 100 accepted, 0 rejected. Final balance of A 4,900,
  sum of entries -10,000, expected balance -5,000, discrepancy 9,900, outgoing
  money beyond the initial balance 5,000.
- Locked (5 runs, identical): 50 accepted, 50 rejected, balance of A 0,
  discrepancy 0.
- Notes: results are deterministic because of the barrier; this is a mechanism
  demonstration, not an occurrence rate. At 50 tasks (section 5) the naive
  discrepancy was 4,900, at 100 tasks it is 9,900: it grows with concurrency.

## 10. Deadlocks on opposite transfers

- Command: `uv run python bench/deadlock_demo.py <unordered|ordered|service> 20 50`
- Commit: `d95e065`
- Setup: 20 account pairs, 50 rounds, each round starts 40 transfers at once
  (A->B and B->A per pair) behind a barrier; 2,000 transfers per run.
  `deadlock_timeout` is lowered to 100 ms for the run and restored afterwards.
  Aborted transfers are not retried.
- Unordered (locks in argument order), 3 runs: 982, 977 and 995 deadlocks out of
  2,000. Median 982 (49.1%).
- Ordered (ascending id, raw SQL), 3 runs: 0, 0, 0 out of 2,000.
- Service (`services.transfers.transfer`), 3 runs: 0, 0, 0 out of 2,000.
- Integrity: the sum of balances was identical before and after every run.
- Interpretation: every pair has its own two accounts and a deadlock aborts one
  of the two transactions, so about 98% of the 1,000 opposite pairs lost one
  transfer without ordering.
- Caveats: simultaneous start via a barrier is a worst case, not a typical
  traffic rate. The default `deadlock_timeout` (1 s) would raise latency but not
  the count. A 5-round quick run gave 99 of 200 (49.5%).



## 11. Property-based tests (Hypothesis)

- Command: `uv run pytest tests/test_properties.py --hypothesis-show-statistics`
  (profile `thorough`: `HYPOTHESIS_PROFILE=thorough`)
- Commits: `96dd53d` (round 1), `c4f0944` (round 2, after the fixes below)
- Test 1 (sequential vs model): 6 regular accounts funded from 2 system accounts
  (USD and EUR) plus a non-existent id; 1-30 random transfers per example, amounts
  from -10 to 5,000; in round 2 an amount can also be "the entire balance of the
  source" or "balance + 1". After every step the service outcome (success or the
  exact domain error) and all balances are compared with a plain-Python model that
  uses the same validation order as the service; at the end: ledger invariants and
  `balance_after` of the latest entry per account.
- Test 2 (parallel batches): 3-6 funded accounts, 5-40 transfers started at once
  behind a barrier; final balances are checked against the accepted transfers,
  plus ledger invariants and `balance_after`.
- Round 1 (`96dd53d`, profile dev): 50 sequential examples, 0 failing, 4 invalid
  (7.79 s); 20 parallel examples, 0 failing (4.39 s). Example outcome `ok` appeared
  in 13 of 54 sequential examples (24.07%): regular accounts started empty, so most
  examples exercised only rejections.
- Round 2 (`c4f0944`), profile dev: 50 sequential examples, 0 failing, 3 invalid
  (9.55 s); 20 parallel examples, 0 failing, 0 invalid (3.55 s). Outcome `ok` in
  30 of 53 examples (56.60%), `boundary=full` in 14 (26.42%), `boundary=over` in
  35 (66.04%).
- Round 2, profile thorough: 300 sequential examples, 0 failing, 5 invalid
  (64.73 s); 60 parallel examples, 0 failing, 3 invalid (12.68 s). Outcome `ok` in
  131 of 305 examples (42.95%), `boundary=full` 39.67%, `boundary=over` 39.02%.
- Bugs found in the service: none. Round 2 ran 50 + 20 examples (dev) and
  300 + 60 examples (thorough) with 0 failing examples.
- Notes: event percentages are the share of examples in which the event occurred
  at least once, not the share of transfers. The parallel test accepts only
  `InsufficientFunds` and `SameAccountTransfer` as rejections.

## 12. Mutation check

- Command: `uv run python bench/mutation_check.py`
- Method: one controlled change at a time in `services/transfers.py`; each run
  executes `test_transfers_service.py`, `test_concurrency.py` and
  `test_properties.py` with a fresh Hypothesis database; the baseline run without
  a mutation passed every time. One run per mutation and profile.

### Round 1 (`96dd53d`, profiles dev and thorough, identical results)

- Remove `FOR UPDATE`: killed by 4 tests (3 concurrency tests and the parallel
  Hypothesis test).
- Remove `ORDER BY id`: survived.
- Skip the currency check: killed by 2 tests.
- Off-by-one in the funds check (`<` to `<=`): killed by 3 tests, all of them
  concurrency tests. The sequential tests and the Hypothesis model missed it.
- Wrong `balance_after` for the sender: killed by 3 tests.
- Finding: two gaps. The sequential Hypothesis test rarely produced a successful
  transfer (accounts started empty), and the funds boundary was not tested
  directly.

### Changes after round 1

- Added `test_transfer_of_the_entire_balance_succeeds`.
- Hypothesis scenarios now fund the accounts first and generate amounts equal to
  the source balance and to balance + 1.

### Round 2 (`c4f0944`, profile dev)

- Remove `FOR UPDATE`: killed by 4 tests.
- Remove `ORDER BY id`: survived.
- Skip the currency check: killed by 2 tests.
- Off-by-one in the funds check: killed by 5 tests, now including the new boundary
  test and the sequential Hypothesis test.
- Wrong `balance_after` for the sender: killed by 3 tests.
- Result: 4 of 5 mutations killed in both rounds.

### Survivor: remove `ORDER BY id`

- Direct check: with the clause removed, `bench/deadlock_demo.py service 20 50`
  gave 0 deadlocks in 2,000 opposite transfers in each of 3 runs.
- Hypothesis (not proven in general): both opposite transfers run the same single
  `WHERE id IN (...) FOR UPDATE` statement, so PostgreSQL locks the rows in the
  same order for both directions with the current plan and data size.
- The clause is kept because it makes the lock order a guarantee of the SQL instead
  of a property of the plan, which can change with table size or statistics. The
  current tests cannot detect its removal.



## 13. Idempotency: concurrent requests with one key

- Command: `uv run python bench/idempotency_demo.py <concurrency>`
- Setup: simultaneous identical requests (same client, key, accounts and amount)
  behind a barrier, one session and connection per request.
- Before (commit `c18e815`, 5 runs, concurrency 20): every run gave 1 successful
  transfer and 19 `IntegrityError`; 0 replayed responses; 1 transfer in the
  database; source balance 999,900 (debited once).
- After (commit `2ffcc09`, 5 runs, concurrency 20): every run gave 20 successful
  results, 19 of them replayed, 1 distinct transfer id, 1 transfer in the
  database, 0 errors; source balance 999,900.
- Time from release to the last response at concurrency 20: before 109 / 113 /
  118 / 127 / 151 ms (median 118); after 76 / 81 / 91 / 93 / 101 ms (median 91).
  The two sets of work differ (rollbacks vs stored responses), so this is not a
  speed-up claim.
- After, by concurrency (one run each): 1 request 31 ms, 5 requests 43 ms
  (4 replayed), 20 requests 75 ms (19 replayed), 50 requests 136 ms (49 replayed);
  always 1 transfer and 0 errors.
- Notes: money was protected before as well, by the unique constraint on
  `transfers` (the script did not print which constraint raised the error). The
  change is that duplicate clients now receive the stored result instead of a
  database error.

## 14. Idempotency: overhead and replay cost

- Overhead on the first execution (`bench/service_transfer.py 2000`, sequential,
  same session):
  - Before (commit `c18e815`): 92 / 103 / 100 tx/s; median 100 tx/s, p50 9.42 ms,
    p95 13.45 ms, p99 16.95 ms.
  - After (commit `2ffcc09`): 72 / 75 / 78 tx/s; median 75 tx/s, p50 12.16 ms,
    p95 16.99 ms, p99 23.06 ms.
  - Delta: throughput -25.0%, p50 +29.1%, p95 +26.3%, p99 +36.0%.
  - The slowest run before (92 tx/s) is faster than the fastest run after
    (78 tx/s), so the overhead is real; run-to-run spread was about 11% before
    and 8% after.
- Replay cost (`bench/idempotency_replay.py 1000`, commit `2ffcc09`, 3 runs):
  - First execution: 67 / 81 / 75 tx/s; median 75 tx/s, p50 12.63 ms, p95 19.03 ms,
    p99 29.28 ms.
  - Replay of the same requests: 216 / 228 / 195 tx/s; median 216 tx/s, p50 4.25 ms,
    p95 6.24 ms, p99 10.09 ms; 1000 of 1000 responses replayed in every run.
  - A replay is 2.9 times faster than the first execution (p95 -67.2%).
- Test stability: `tests/test_idempotency.py` with `--count=20`: 220 of 220 passed
  (58.56 s). Whole suite: 65 passed.
- Notes: the added cost comes from two extra statements per transfer (claiming the
  key and storing the response) and one extra row write; the split between them
  was not profiled. Merging these round trips is a candidate optimization for
  stage 6. Sequential, new session per request, one machine (Docker on WSL2).


## 15. Concurrency strategies compared

Latency percentiles (p50, p95, p99) are calculated separately for each run, then the median of the three run-level values is reported. `retries/transfer` is also reported as the median across the three runs. `gave_up` is the total across all three runs.

- Command: `uv run python bench/strategies_bench.py`
- Summary command: `uv run python bench/summarize_strategies.py --commit 9d4c400`
- Benchmark commit: `9d4c400`
- Raw results: `bench/results/strategies.jsonl`

- Strategies (same transfer workload and ascending account update order):
  - **Pessimistic:** `SELECT ... ORDER BY id FOR UPDATE`.
  - **Optimistic:** plain read, then `UPDATE ... WHERE balance = <value read>` on both rows; rollback and retry when an update affects no row.
  - **Serializable:** `SERIALIZABLE` isolation, retry on serialization failure (`40001`).

- Scenarios:
  - **Disjoint:** each client has its own two accounts.
  - **Hot:** all clients debit one shared system account.
  - **Opposite:** random transfers between four shared accounts.

- Method: closed-loop workload, one connection per client, 2 s warm-up, 10 s measurement window, 1 / 10 / 50 clients, 3 runs per configuration. Strategies were interleaved within each scenario and client count.
- Retries use randomized backoff and stop after 100 attempts per transfer. Latency is measured from the first attempt to commit, including retries.
- After every run, the benchmark checks that each balance equals its initial value plus the sum of its entries, the sum of balances is unchanged, and the number of transfer rows equals the number of committed transfers.
- Invariant failures: 0 of 81 runs (27 configurations × 3 runs; every configuration passed all three runs).


### Results

Throughput is the median across three runs; the range shows the minimum and maximum. Latencies are in milliseconds. Retries/transfer is the reported average; `gave_up` is the total across three runs. Invariants show successful runs out of three.

| Scenario | Clients | Strategy | tx/s (range) | p50 | p95 | p99 | Retries/transfer | Gave up | Invariants |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|
| disjoint | 1 | pessimistic | 134.5 (129.8–135.8) | 7.07 | 9.80 | 12.34 | 0.00 | 0 | 3/3 |
| disjoint | 1 | optimistic | 134.6 (134.2–139.0) | 6.96 | 9.97 | 12.54 | 0.00 | 0 | 3/3 |
| disjoint | 1 | serializable | 134.1 (129.4–136.7) | 7.18 | 9.76 | 12.64 | 0.00 | 0 | 3/3 |
| disjoint | 10 | pessimistic | 865.8 (861.9–883.7) | 11.04 | 14.48 | 17.30 | 0.00 | 0 | 3/3 |
| disjoint | 10 | optimistic | 876.9 (870.1–880.2) | 11.06 | 14.18 | 16.59 | 0.00 | 0 | 3/3 |
| disjoint | 10 | serializable | 864.6 (813.1–886.2) | 11.18 | 14.60 | 17.31 | 0.00 | 0 | 3/3 |
| disjoint | 50 | pessimistic | 919.6 (788.8–932.2) | 52.91 | 67.06 | 73.81 | 0.00 | 0 | 3/3 |
| disjoint | 50 | optimistic | 902.8 (899.9–913.6) | 53.88 | 66.90 | 75.01 | 0.00 | 0 | 3/3 |
| disjoint | 50 | serializable | 903.8 (890.7–922.1) | 52.94 | 66.26 | 73.19 | 0.01 | 0 | 3/3 |
| hot | 1 | pessimistic | 137.2 (135.4–137.8) | 6.91 | 9.88 | 13.21 | 0.00 | 0 | 3/3 |
| hot | 1 | optimistic | 138.8 (134.9–139.5) | 6.88 | 9.64 | 12.06 | 0.00 | 0 | 3/3 |
| hot | 1 | serializable | 134.3 (133.8–136.4) | 6.94 | 10.01 | 13.08 | 0.00 | 0 | 3/3 |
| hot | 10 | pessimistic | 166.8 (162.4–172.1) | 18.09 | 101.83 | 1220.22 | 0.00 | 0 | 3/3 |
| hot | 10 | optimistic | 79.8 (74.5–79.9) | 18.51 | 576.12 | 1038.91 | 6.73 | 0 | 3/3 |
| hot | 10 | serializable | 107.8 (106.8–108.0) | 9.23 | 444.98 | 924.26 | 4.27 | 112 | 3/3 |
| hot | 50 | pessimistic | 150.3 (146.6–152.8) | 174.18 | 1143.26 | 1899.16 | 0.00 | 0 | 3/3 |
| hot | 50 | optimistic | 41.2 (40.7–41.5) | 674.92 | 4017.36 | 5662.08 | 14.97 | 6 | 3/3 |
| hot | 50 | serializable | 34.7 (33.6–35.2) | 36.32 | 2762.23 | 3226.79 | 21.73 | 270 | 3/3 |
| opposite | 1 | pessimistic | 137.7 (136.1–140.7) | 6.79 | 9.65 | 12.23 | 0.00 | 0 | 3/3 |
| opposite | 1 | optimistic | 133.5 (133.1–137.9) | 7.04 | 9.86 | 12.99 | 0.00 | 0 | 3/3 |
| opposite | 1 | serializable | 135.9 (135.9–138.2) | 6.94 | 9.55 | 12.95 | 0.00 | 0 | 3/3 |
| opposite | 10 | pessimistic | 208.7 (205.4–210.9) | 22.89 | 156.40 | 194.64 | 0.00 | 0 | 3/3 |
| opposite | 10 | optimistic | 123.4 (120.9–124.8) | 15.71 | 369.32 | 697.47 | 4.28 | 0 | 3/3 |
| opposite | 10 | serializable | 145.9 (108.4–151.5) | 15.90 | 307.49 | 541.11 | 5.48 | 31 | 3/3 |
| opposite | 50 | pessimistic | 193.3 (190.3–194.1) | 30.18 | 1414.76 | 2831.16 | 0.00 | 0 | 3/3 |
| opposite | 50 | optimistic | 77.1 (74.1–84.1) | 23.95 | 3035.28 | 4567.22 | 6.87 | 2 | 3/3 |
| opposite | 50 | serializable | 56.2 (45.7–60.0) | 277.42 | 2551.98 | 3201.15 | 17.88 | 118 | 3/3 |

### Observations

- **Disjoint:** all three strategies performed similarly. Throughput ranges overlap across strategies at each client count, and retries were practically absent. With little contention, the choice of locking strategy had limited impact.
- **Hot:** pessimistic locking was the clear throughput winner at 10 and 50 clients. At 50 clients it achieved 150.3 tx/s, compared with 41.2 for optimistic locking and 34.7 for `SERIALIZABLE`. The alternatives also incurred substantial retry overhead and gave up some operations after exhausting the retry budget.
- **Opposite:** pessimistic locking was also the clear throughput winner at 10 and 50 clients. At 50 clients it achieved 193.3 tx/s, compared with 77.1 for optimistic locking and 56.2 for `SERIALIZABLE`.
- With one client, the strategies performed similarly in all three scenarios.
- Pessimistic locking avoids application-level retries in these measured scenarios, but it does not eliminate waiting. In the hot scenario with 50 clients, its p95 latency reached 1143.26 ms and p99 reached 1899.16 ms.
- All configurations preserved the checked invariants. However, passing invariant checks does not mean every requested operation succeeded: `gave_up` records operations that exhausted their retry budget.

### Caveats

- The benchmark ran on a single machine, with PostgreSQL in Docker on WSL2 and one Python process generating the load. A separate 50-client `disjoint` run achieved 588.6 tx/s, compared with approximately 900 tx/s in the original 10- and 50-client runs. CPU and memory utilization were not recorded during the check, so generator saturation cannot be confirmed. The original `disjoint` results may be limited by the load generator rather than PostgreSQL.
- The benchmark does not include the idempotency layer or insufficient-funds checks. Balances are not exhausted, so insufficient-funds behavior is not exercised. This isolates the concurrency-control comparison.
- The optimistic variant checks both rows it read, using the balance as a version value. An A-B-A change is harmless for this transfer operation because the balance returns to the same value. Checking only the debited row would produce fewer conflicts and was not measured.
- The workload is closed-loop: each client starts its next transfer after the previous one completes. Latency therefore includes queueing and contention at the configured client count. It does not represent a fixed-rate open-loop arrival workload.
- Results describe this benchmark implementation and environment, not a universal performance ranking or a production throughput guarantee.
- Latency and throughput count only transfers that committed. Transfers that gave up after 100 attempts are excluded from both, which flatters strategies that give up: for example, `SERIALIZABLE` in the hot scenario at 10 clients has a lower p50 than pessimistic locking (9.23 ms versus 18.09 ms) while giving up 112 operations. Read latency together with `gave_up`.
- The optimistic and serializable results depend on the retry policy (up to 100 attempts, randomized exponential backoff capped at 20 ms). Other budgets or backoff schedules were not measured and would change retries, `gave_up` and throughput.
- Pessimistic locking at 10 clients on the hot account has p95 101.83 ms but p99 1220.22 ms. The long tail was not investigated.


## 16. Reversals: cost and concurrency

- Command: `uv run python bench/reversal_bench.py 1000`, commit `2cb143c`
- Sequential, a new session per operation, 1,000 transfers then 1,000 reversals of the same transfers; 100 warm-up pairs not measured; 3 runs.
- Transfers:
  - Run 1: 82 tx/s, p50 10.90 ms, p95 18.19 ms, p99 26.14 ms
  - Run 2: 88 tx/s, p50 10.53 ms, p95 15.06 ms, p99 21.46 ms
  - Run 3: 87 tx/s, p50 10.55 ms, p95 15.52 ms, p99 22.44 ms
  - Median: 87 tx/s, p50 10.55 ms, p95 15.52 ms, p99 22.44 ms
- Reversals:
  - Run 1: 62 tx/s, p50 14.95 ms, p95 21.95 ms, p99 29.98 ms
  - Run 2: 60 tx/s, p50 15.20 ms, p95 22.99 ms, p99 35.75 ms
  - Run 3: 62 tx/s, p50 14.90 ms, p95 21.26 ms, p99 28.76 ms
  - Median: 62 tx/s, p50 14.95 ms, p95 21.95 ms, p99 29.98 ms
- Delta of a reversal vs a transfer:
  - Throughput: -28.7%.
  - p50 latency: +41.7%.
  - p95 latency: +41.4%.
  - p99 latency: +33.6%.
- The fastest reversal run (62 tx/s) was slower than the slowest
  transfer run (82 tx/s). The observed throughput ranges did not overlap.
- A reversal runs more statements than a transfer (lock of the original row, existence check, entries read, one update and one insert per entry); the split was not profiled.
- Concurrency tests (`-m concurrency --count=20`, reversals and reconciliation): 80 passed, 0 failed (380 deselected).
- Balance of the user account after all reversals: 0 (expected 0).

## 17. Reconciliation: runtime and detection

- Command: `uv run python bench/reconcile_bench.py <transfers> 1000 3`, commit `2cb143c`
- Data: synthetic and consistent, 1 system account and 1,000 user accounts, two entries per transfer; generated with triggers disabled.
- 100,000 entries (50,000 transfers): runs 0.39 s / 0.38 s / 0.30 s; median 0.38 s.
- 1,000,000 entries (500,000 transfers): runs 3.22 s / 2.97 s / 3.13 s; median 3.13 s.
- All checks ran on one `REPEATABLE READ, READ ONLY` snapshot; one warm-up run is not counted.
- Injected corruption on the 1M-entry ledger (the data was restored after each):
  - account balance +1: detected=True, flagged `balance_matches_entries: 1`, `total_balance_is_zero: 1`, 3.17 s.
  - `balance_after` of one entry +5: detected=True, flagged `balance_after_is_running_sum: 1`, 2.69 s.
  - amount of one entry +1: detected=True, flagged `balance_matches_entries: 1`, `balance_after_is_running_sum: 499001`, `transfers_sum_to_zero: 1`, 3.07 s.
- After restoring the data: ok=True.
- Notes: the time to detect equals the time of one full reconciliation. A single-process, single-connection run on one machine (Docker on Windows). The per-check cost was not measured separately.
- Test coverage of detection: 5 tampering cases and one concurrent-snapshot test (60 transfers while reconciling in a loop, 0 false alarms) in `tests/test_reconciliation.py`.
- Additional concurrency run: `uv run pytest tests/test_reversals.py tests/test_reconciliation.py -m concurrency --count=20 -q` — 80 passed, 380 deselected in 74.29 s.



## 18. Cost of the audit log and holds

- Command: `uv run python bench/service_transfer.py 2000`.
- Workload: 100 warm-up transfers followed by 2,000 measured
  sequential transfers through the service layer.
- Each operation uses a new SQLAlchemy async session.
- Two runs per code version, performed in one benchmarking session
  on the same machine and PostgreSQL instance.
- Each version used a separate database with the schema corresponding
  to its Alembic revision. The benchmark reset only its dedicated database.

### Results

| Version | Commit | Run | Throughput | p50 | p95 | p99 |
|---|---|---:|---:|---:|---:|---:|
| Before audit | `4c2c6eb` | 1 | 75 tx/s | 12.65 ms | 18.77 ms | 24.46 ms |
| Before audit | `4c2c6eb` | 2 | 83 tx/s | 11.38 ms | 15.91 ms | 20.72 ms |
| Before audit | `4c2c6eb` | Mean (2 runs) | 79 tx/s | 12.02 ms | 17.34 ms | 22.59 ms |
| After audit | `b31d631` | 1 | 69 tx/s | 13.25 ms | 21.20 ms | 29.56 ms |
| After audit | `b31d631` | 2 | 73 tx/s | 13.23 ms | 17.66 ms | 22.13 ms |
| After audit | `b31d631` | Mean (2 runs) | 71 tx/s | 13.24 ms | 19.43 ms | 25.85 ms |
| After holds | `7816230` | 1 | 72 tx/s | 13.03 ms | 19.06 ms | 25.05 ms |
| After holds | `7816230` | 2 | 73 tx/s | 12.90 ms | 18.54 ms | 24.03 ms |
| After holds | `7816230` | Mean (2 runs) | 72.5 tx/s | 12.97 ms | 18.80 ms | 24.54 ms |

*Mean values are arithmetic averages of two runs, not medians.*

### Observed differences

Compared with the version before the audit log:

- Throughput: -10.1%.
- p50 latency: +10.2%.
- p95 latency: +12.1%.
- p99 latency: +14.4%.

Compared with the version after the audit log, the final version with holds showed:

- Throughput: +2.1%.
- p50 latency: -2.0%.
- p95 latency: -3.2%.
- p99 latency: -5.1%.

Compared with the original version, the final version showed:

- Throughput: -8.2%.
- p50 latency: +7.9%.
- p95 latency: +8.4%.
- p99 latency: +8.6%.

### Interpretation and caveats

- The audit-log version was slower in both measured runs than the
  original version. The observed difference is consistent with an
  additional cost, but two runs are insufficient to establish its
  precise magnitude.
- The controlled remeasurement indicates that the audit added
  approximately 6–10% to sequential transfer latency: about 6% in the
  earlier session and about 10% in this session. The holds version
  showed no measurable additional transfer cost compared with the
  audit-log version.
- The final holds version was slightly faster than the audit-log
  version in these measurements. This does not demonstrate that holds
  improve transfer performance; the difference may be measurement noise.
- An earlier session gave 83 / 78 / 65 tx/s for the same three versions;
  the last value (65) was not reproduced in this controlled run, so it
  is attributed to drift of the machine between sessions.
- The benchmark measures the complete service operation. It does not
  isolate the cost of the audit insert, indexes, foreign-key checks,
  or other individual database statements.
- Separate databases were used to preserve the schema corresponding
  to each code version. All databases ran on the same PostgreSQL
  instance.
- Only two runs per version were collected. The results are indicative,
  not a statistically robust performance estimate.
- The p95 and p99 values are arithmetic means of the corresponding
  percentiles from two individual runs; they are not percentiles
  calculated from a pooled sample of both runs.
- This is a sequential benchmark, not a concurrent throughput test.
- Results describe this machine, database configuration, and benchmark
  implementation. They are not production throughput guarantees.


## 19. Holds: cost of each operation

- Command: `uv run python bench/holds_bench.py 1000`, commit `7816230`;
  sequential, a new session per operation, 3 runs, 100 warm-up rounds
  of every path.
- Transfers: median 64 tx/s, p50 15.01 ms, p95 20.26 ms, p99 24.56 ms.
- Holds: median 69 tx/s, p50 13.81 ms, p95 18.33 ms, p99 22.02 ms.
- Captures: median 53 tx/s, p50 17.94 ms, p95 25.40 ms, p99 32.61 ms.
- Voids: median 72 tx/s, p50 13.46 ms, p95 17.48 ms, p99 21.03 ms.
- Reconciliation of the data created by the run: `ok=True` in every run.
- Notes:
  - All holds use one source account, so there is no contention.
  - A capture writes two entries and performs additional hold-related
    database operations, including locking and settling the hold.
    Its median throughput was 53 tx/s, compared with 64 tx/s for transfers.
    The individual cost of these additional operations was not profiled.
  - Holds and voids are faster than transfers in these runs; they write no
    entries and change only `held` (not `balance`). The cause was not profiled.

## 20. Reconciliation with 12 checks

- Command: `uv run python bench/reconcile_bench.py <transfers> 1000 3`,
  commit `7816230`.
- 100,000 entries (50,000 transfers): median 0.31 s.
- 1,000,000 entries (500,000 transfers): median 3.34 s.
- Day 12, seven checks, commit `2cb143c`:
  - 100,000 entries: 0.38 s.
  - 1,000,000 entries: 3.13 s.
- Adding five checks showed no measurable performance difference:
  - 100,000 entries: 0.31 s vs 0.38 s.
  - 1,000,000 entries: 3.34 s vs 3.13 s.
  - The measurement ranges at one million entries almost overlap.
  - The benchmark seed already includes `audit_log`, so the audit check
    is included in the measured workload.
- Injected corruption on 1M entries:
  - Account balance +1: detected; `balance_matches_entries` and
    `total_balance_is_zero` flagged; 3.29 s.
  - `balance_after` +5: detected; `balance_after_is_running_sum` flagged;
    3.14 s.
  - Entry amount +1: detected; `balance_matches_entries`,
    `balance_after_is_running_sum` and `transfers_sum_to_zero` flagged;
    3.97 s.
  - The `balance_after_is_running_sum` check reported 499,001 violations
    after one entry amount was corrupted. A single incorrect entry affects
    all subsequent running balances for that account. The report includes
    at most 10 examples, while the total violation count remains exact.
- After restoring the data, reconciliation returned `ok=True`.
- Tests of detection: tampering cases for the audit log and for holds in
  `tests/test_reconciliation.py`; `available_balance_non_negative` duplicates
  a database constraint and cannot be triggered without removing it.

## 21. Stability of the new concurrency tests

- Command:
  `uv run pytest tests/test_holds.py tests/test_audit.py -m concurrency --count=20 -q`
- Result: 160 passed, 0 failed, 560 deselected (261.69 s).
- Includes: 100 parallel holds, opposite holds (deadlock check), parallel
  captures with different and with the same key, capture racing with void,
  a hold racing with a transfer, parallel audited transfers.



## 22. HTTP cost of the API

- Commands:
  - Service reference: `uv run python bench/service_transfer.py 2000`.
  - API: `uv run python bench/api_bench.py 1000 http://127.0.0.1:8001`.
  - Server: `uv run uvicorn ledger.main:app --host 127.0.0.1 --port 8001`
    (one worker).
  - Client and server on the same machine. Measured revision: `125917a`.
    Service benchmark implementation: `eda1741`; API benchmark implementation:
    `dc16792` (diagnostic output changes were uncommitted).
- Sequential requests over one keep-alive connection; 100 warm-up requests
  per API phase; 3 runs.
- Service layer, system -> user transfer (reference, same session):
  - Run 1: 66 tx/s, p50 14.00 ms, p95 20.61 ms, p99 29.22 ms.
  - Run 2: 60 tx/s, p50 15.42 ms, p95 23.76 ms, p99 33.63 ms.
  - Run 3: 62 tx/s, p50 15.29 ms, p95 21.59 ms, p99 33.14 ms.
  - Median: 62 tx/s, p50 15.29 ms, p95 21.59 ms, p99 33.14 ms.
- API, POST /v1/transfers a -> b, first execution:
  - Run 1: 37 tx/s, p50 25.45 ms, p95 36.32 ms, p99 52.53 ms.
  - Run 2: 36 tx/s, p50 26.10 ms, p95 36.52 ms, p99 54.16 ms.
  - Run 3: 37 tx/s, p50 25.67 ms, p95 35.91 ms, p99 44.42 ms.
  - Median: 37 tx/s, p50 25.67 ms, p95 36.32 ms, p99 52.53 ms.
- API, POST /v1/transfers, stored results (idempotent replay):
  - Run 1: 62 tx/s, p50 15.17 ms, p95 22.76 ms, p99 32.17 ms.
  - Run 2: 62 tx/s, p50 15.22 ms, p95 21.11 ms, p99 33.01 ms.
  - Run 3: 64 tx/s, p50 14.85 ms, p95 21.57 ms, p99 27.41 ms.
  - Median: 62 tx/s, p50 15.17 ms, p95 21.57 ms, p99 32.17 ms.
- API, GET /v1/accounts/{id}:
  - Run 1: 88 tx/s, p50 10.76 ms, p95 15.49 ms, p99 19.79 ms.
  - Run 2: 91 tx/s, p50 10.38 ms, p95 15.39 ms, p99 19.72 ms.
  - Run 3: 90 tx/s, p50 10.53 ms, p95 15.14 ms, p99 21.85 ms.
  - Median: 90 tx/s, p50 10.53 ms, p95 15.39 ms, p99 19.79 ms.
- API, GET with an invalid key (401):
  - Run 1: 94 tx/s, p50 10.01 ms, p95 15.02 ms, p99 21.28 ms.
  - Run 2: 92 tx/s, p50 10.25 ms, p95 15.22 ms, p99 22.44 ms.
  - Run 3: 92 tx/s, p50 10.31 ms, p95 15.17 ms, p99 23.48 ms.
  - Median: 92 tx/s, p50 10.25 ms, p95 15.17 ms, p99 22.44 ms.
- Delta of the API transfer vs the service reference:
  throughput -40.3%, p95 +68.2%.
- All three API runs returned the expected status codes in every phase:
  201, 201, 200 and 401 respectively. Unexpected responses: 0.
  Reconciliation: `ok=True` in all three runs.
- Notes: the API adds JSON parsing and validation, two extra statements
  (key lookup and ownership check), response serialization and the HTTP
  stack; client and server compete for the same CPU. The split was not
  profiled. The transfers differ (system -> user in the reference,
  user -> user through the API).

## 23. Authorization mutation check

- Command: `uv run python bench/mutation_check.py api`.
  Implementation commit: `1c49005`; measured revision: `125917a`.
  Tests: `tests/test_api.py`, `tests/test_api_bola.py`.
  Baseline passed.
- Any client can read any account: KILLED by 1 test.
- Ownership check of transfer accounts always passes: KILLED by 5 tests.
- Any client can read any transfer: KILLED by 1 test.
- Any client can reverse any transfer: KILLED by 1 test.
- Request bodies accept unknown fields: KILLED by 3 tests.
- Killed: 5 of 5. Survived: 0.
- Authorization attacks tested: 7 (read account, steal from an account,
  push into an account, move between foreign accounts, draw from a system
  account, read a transfer, reverse a transfer).
  Each attack against a foreign object and a missing object returned
  the same 404 status and error code. Database snapshots were unchanged:
  7 of 7 passed.
- Owner controls: 6 of 6 operations succeeded for the owning client.
  Access to a system account was separately rejected, including for
  an authenticated client.

## 24. API stability and coverage

- Command:
  `uv run pytest tests/test_api.py tests/test_api_bola.py --count=20 -q`.
  Result: 1380 passed, 0 failed.
- Includes 20 concurrent identical POST requests in
  `test_20_parallel_identical_requests_create_one_transfer`:
  one transfer is created, all 20 responses return 201, 19 responses
  carry `Idempotent-Replayed: true`, and the source balance is debited once.
- Coverage command:
  `uv run pytest --cov=ledger --cov-report=term-missing -q`.
  Result: 229 passed; total coverage: 93% (793 statements, 54 missed).
- Modules below 100% coverage:
  - `api/accounts.py`: 93%.
  - `api/deps.py`: 86%.
  - `api/middleware.py`: 91%.
  - `api/transfers.py`: 84%.
  - `cli.py`: 67%.
  - `db/session.py`: 78%.
  - `services/accounts.py`: 83%.
  - `services/clients.py`: 82%.
  - `services/idempotency.py`: 94%.
  - `services/queries.py`: 84%.
  - `services/reconciliation.py`: 97%.
  - `services/reversals.py`: 98%.
  - `services/transfers.py`: 99%.
- Coverage gaps identify unexecuted lines, not necessarily defects.


## 25. Statement query plans on a large ledger (index check)

- Command: `uv run python bench/statement_bench.py`, commit `fde5a9c`, **4 successful runs**.
- Data: 1,000,000 entries, 1 system account, 1 big account (100,000 entries) and 10,000 regular accounts with 40 entries each; created with triggers disabled.
- The statement query is the one the service runs (`build_statement_query`), page of 50, `EXPLAIN (ANALYZE, BUFFERS)`, second run (warm), values inlined as literals. "Without the index" means `entries_account_id_id_idx` dropped in a transaction that was rolled back.
- Regular account (about 40 entries), first page:
  - With the index: **0.122, 0.114, 0.114, 0.119 ms**; plan: `Index Scan Backward using entries_account_id_id_idx`.
  - Without the index: **51.963, 60.015, 48.894, 42.038 ms**; plan: `Parallel Seq Scan`.
- Big account (100k entries), first page:
  - With the index: **0.179, 0.198, 0.167, 0.155 ms**; plan: `entries_pkey`.
  - Without the index: **0.189, 0.263, 0.748, 0.183 ms**; plan: `entries_pkey`.
- Big account, keyset page in the middle (`id < 500000`):
  - With the index: **0.191, 0.174, 0.251, 0.273 ms**; plan: `entries_pkey`.
  - Without the index: **0.180, 0.224, 0.210, 0.249 ms**; plan: `entries_pkey`.
- Notes: this corrects the limitation of section 4, where one account owned half of the table and the planner never used the index. Here most accounts own a tiny share, which is the case the index is for. The regular-account query uses the composite index when it is available; without it, PostgreSQL scans the table in parallel. For the big account, PostgreSQL chooses the primary-key index in both configurations. The plans use literals; the application sends bound parameters, so a generic plan is possible after several executions (not checked).

## 26. Statement pagination through HTTP

- Same benchmark (`bench/statement_bench.py`), the server runs with one worker on the same machine, one keep-alive connection, sequential requests. **Four successful runs.**
- Whole statement of the big account, 200 entries per page: **500 pages, 100,000 entries**, IDs match the database exactly: **True**.
- Page latency across all pages:
  - p50: **14.46, 14.62, 13.96, 13.87 ms**
  - p95: **18.74, 20.71, 18.22, 18.48 ms**
  - p99: **27.73, 27.22, 39.75, 36.39 ms**
- Median latency of 20 sampled pages, per run:
  - First page: **15.59, 13.98, 14.97, 13.95 ms**
  - Middle page: **15.19, 15.19, 13.84, 13.88 ms**
  - Last page: **14.30, 14.26, 13.96, 14.64 ms**
- First page (50 entries) of 2,000 random regular accounts:
  - Throughput: **84, 84, 83, 83 tx/s**
  - p50: **10.97, 11.16, 11.16, 11.20 ms**
  - p95: **16.11, 15.15, 16.01, 15.72 ms**
  - p99: **25.53, 21.32, 21.81, 29.00 ms**
  - Unexpected statuses: **0** in all four runs.
- Notes: the first, middle and last page latencies are close to each other, indicating that page depth does not materially increase latency in this benchmark. This is consistent with the purpose of keyset pagination: it avoids the depth-dependent offset scan. Client and server compete for the same CPU, and the split of the time was not profiled.

## 27. Authorization mutation check, second round

- Command: `uv run python bench/mutation_check.py api`, commit `fde5a9c`; tests exercised by the mutation run include `test_api.py`, `test_api_bola.py`, `test_statements.py` and `test_api_holds.py`. Baseline passed: all tests passed without mutations.
- Day 14 mutants (5):
  - Any client can read any account: **KILLED** by `test_foreign_objects_are_indistinguishable_from_missing_ones[read_account]`.
  - Ownership check of transfer accounts always passes: **KILLED** by 8 tests, including the BOLA cases for statement access, transfers and holding foreign money.
  - Any client can read any transfer: **KILLED** by `test_foreign_objects_are_indistinguishable_from_missing_ones[read_transfer]`.
  - Any client can reverse any transfer: **KILLED** by `test_foreign_objects_are_indistinguishable_from_missing_ones[reverse_foreign_transfer]`.
  - Request bodies accept unknown fields: **KILLED** by 4 tests covering account creation, transfers and hold creation.
- New statement and hold mutants:
  - Statement does not check account ownership: **KILLED** by `test_foreign_objects_are_indistinguishable_from_missing_ones[read_statement]`.
  - Statement shows the entries of every other account: **KILLED** by 5 tests, including statement ordering, complete pagination, pagination stability, cross-account cursor isolation and capture.
  - Cursor boundary repeats the last entry of the previous page: **KILLED** by 4 tests covering complete pagination, exact page-size multiples, pagination stability and kind filtering.
  - Account list leaks accounts of other clients: **KILLED** by `test_the_account_list_is_scoped_and_paginated`.
  - Any client can read any hold: **KILLED** by `test_foreign_objects_are_indistinguishable_from_missing_ones[read_foreign_hold]`.
  - Hold creation skips the ownership check: **KILLED** by 2 BOLA cases: `hold_foreign_money` and `hold_into_foreign_account`.
- Killed: **11 of 11**. Survived: **0**. The mutation script restored the original files.
- Authorization attacks tested (BOLA): **13** — the 7 from day 14 plus statement access, two ways of holding someone else's money, capture, void and reading a foreign hold. The tests compare foreign and missing objects; the owner-control cases are also exercised for the 12 attacks that apply to owner access.

## 28. Stability and coverage

- Command: `uv run pytest tests/test_statements.py tests/test_api_holds.py tests/test_api_bola.py tests/test_pagination.py --count=20 -q`: **1840 passed, 0 failed**, in **420.51 seconds**.
- The selected test suites include concurrent HTTP capture tests:
  - 20 parallel captures with different idempotency keys.
  - 20 parallel captures with the same idempotency key; the test checks that one request performs the capture and the other 19 are marked with `Idempotent-Replayed: true`.
- Coverage: **91% total** (993 statements, 85 missed).
- Not covered:
  - `src/ledger/__init__.py`: 1 statement.
  - `src/ledger/api/accounts.py`: 3 statements.
  - `src/ledger/api/deps.py`: 3 statements.
  - `src/ledger/api/holds.py`: 5 statements.
  - `src/ledger/api/middleware.py`: 2 statements.
  - `src/ledger/api/transfers.py`: 4 statements.
  - `src/ledger/cli.py`: 31 statements.
  - `src/ledger/db/session.py`: 2 statements.
  - `src/ledger/services/accounts.py`: 11 statements.
  - `src/ledger/services/clients.py`: 3 statements.
  - `src/ledger/services/idempotency.py`: 1 statement.
  - `src/ledger/services/queries.py`: 7 statements.
  - `src/ledger/services/reconciliation.py`: 2 statements.
  - `src/ledger/services/reversals.py`: 1 statement.
  - `src/ledger/services/statements.py`: 8 statements.
- Key new service coverage: `services/pagination.py` **100%**, `services/holds.py` **100%**, `services/statements.py` **84%**. The hold API router has **83%** coverage.
- The committed `docs/openapi.json` is checked against the application schema by a test in `tests/test_openapi.py`.



## 29. Observability overhead: HTTP benchmark

### 29.1. Methodology

The HTTP benchmark was executed with `bench/api_bench.py`, using 1,000 measured requests per phase and three runs per configuration.

Four phases were measured:

1. First execution of a transfer (`POST /v1/transfers`).
2. Idempotent replay of a previously stored transfer.
3. Account retrieval (`GET /v1/accounts/{id}`).
4. Authentication failure (`GET` with an invalid API key).

Each run completed with the expected HTTP statuses, zero unexpected responses, and successful reconciliation.

Configurations:

| Variant | Revision | Configuration |
|---|---|---|
| A — baseline | `7c56fb0` (Stage 5) | No observability instrumentation |
| B — metrics | `41acc8f` (Stage 6) | Metrics enabled, `LOG_LEVEL=WARNING` |
| C — metrics + logs | `41acc8f` (Stage 6) | Metrics enabled, JSON access logs, `LOG_LEVEL=INFO` |
| A2 — baseline again | `7c56fb0` (Stage 5) | Same baseline measured after B and C |

All runs used the same local benchmark script and database setup. The server listened on `127.0.0.1:8001`.

### 29.2. Results

Values below are medians across three runs.

| Scenario | Variant | Throughput (tx/s) | p50 (ms) | p95 (ms) | p99 (ms) |
|---|---|---:|---:|---:|---:|
| First transfer | A | 42 | 21.66 | 33.55 | 53.91 |
| First transfer | B | 46 | 20.63 | 29.52 | 41.74 |
| First transfer | C | 45 | 20.59 | 31.02 | 41.61 |
| First transfer | A2 | 45 | 20.67 | 29.54 | 46.76 |
| Idempotent replay | A | 72 | 12.74 | 20.47 | 34.39 |
| Idempotent replay | B | 79 | 11.50 | 18.54 | 26.42 |
| Idempotent replay | C | 79 | 11.59 | 19.18 | 27.11 |
| Idempotent replay | A2 | 80 | 11.47 | 17.62 | 25.36 |
| Account retrieval | A | 103 | 8.88 | 14.16 | 22.48 |
| Account retrieval | B | 112 | 8.06 | 13.80 | 17.56 |
| Account retrieval | C | 113 | 8.00 | 13.07 | 19.06 |
| Account retrieval | A2 | 116 | 7.84 | 12.07 | 17.21 |
| Invalid API key | A | 109 | 8.26 | 13.60 | 21.63 |
| Invalid API key | B | 122 | 7.41 | 12.19 | 18.39 |
| Invalid API key | C | 121 | 7.48 | 11.66 | 17.54 |
| Invalid API key | A2 | 119 | 7.71 | 13.72 | 18.11 |

### 29.3. Baseline drift and comparison

A and A2 use the same Stage 5 revision, but were measured at different points in the session.

The baseline measurements were not identical:

- First transfer throughput changed from 42 to 45 tx/s.
- Replay throughput changed from 72 to 80 tx/s.
- Account retrieval throughput changed from 103 to 116 tx/s.
- Invalid-key throughput changed from 109 to 119 tx/s.

This indicates measurable variation in the local test environment.

For a more balanced comparison, B and C were compared against the arithmetic mean of A and A2.

| Scenario | B throughput delta | B p95 delta | C throughput delta | C p95 delta |
|---|---:|---:|---:|---:|
| First transfer | +5.7% | -6.4% | +3.4% | -1.7% |
| Idempotent replay | +3.9% | -2.7% | +3.9% | +0.7% |
| Account retrieval | +2.3% | +5.2% | +3.2% | -0.3% |
| Invalid API key | +7.0% | -10.8% | +6.1% | -14.6% |

A negative p95 delta means lower latency.

The results do not show a consistent latency regression attributable to metrics or JSON access logging. The differences are small enough to be affected by the observed baseline drift. This benchmark therefore does not establish that observability has zero overhead; it shows that no clear regression was measurable under this local workload.

### 29.4. JSON access log volume

For variant C, the log file contained:

| Metric | Result |
|---|---:|
| Access log records | 13,200 |
| JSON access log bytes | 3,965,689 |
| Average bytes per request | 300.43 |

The byte count includes UTF-8 encoded JSON records and their line endings. PowerShell wrapper output was excluded by filtering for `event = "http_request"`.

The average record size is approximately 300 bytes per request.

### 29.5. Limitations

- These are local Windows measurements, not production capacity estimates.
- The benchmark uses sequential phases and does not model a representative production traffic distribution.
- A and A2 demonstrate that machine and environment drift can affect the results.
- The measurements do not isolate CPU, database, network, or event-loop costs.
- The log volume measurement describes the tested request mix, not every possible log event.

---

## 30. Row-lock timing under contention

### 30.1. Methodology

The benchmark `bench/lock_wait_demo.py` was executed three times with:

```powershell
uv run python bench/lock_wait_demo.py 20 100 http://127.0.0.1:8001
```

Each scenario used 20 concurrent clients performing 100 requests each.

Two workloads were compared:

- **Disjoint accounts:** clients operate on separate account rows.
- **Hot account:** clients contend for a shared account row.

The Stage 6 server ran with `LOG_LEVEL=INFO`, with JSON output redirected to a file.

Values below are medians across three runs.

### 30.2. Results

| Metric | Disjoint accounts | Hot account |
|---|---:|---:|
| Throughput | 84 req/s | 80 req/s |
| Client latency p50 | 88.9 ms | 182.2 ms |
| Client latency p95 | 884.9 ms | 608.8 ms |
| Server request duration mean | 32.1 ms | 232.7 ms |
| Server request duration p95 | 49.6 ms | 783.2 ms |
| Lock statement duration mean | 1.7 ms | 212.6 ms |
| Lock statement duration p95 | 3.6 ms | 747.4 ms |
| Lock duration / mean request duration | 5% | 92% |

### 30.3. Interpretation

Contention on a shared account row substantially increases server-side request duration.

In the hot-account workload:

- Mean server request duration increases from 32.1 ms to 232.7 ms.
- Mean lock statement duration increases from 1.7 ms to 212.6 ms.
- The lock statement accounts for approximately 92% of mean server request duration, compared with 5% for disjoint accounts.

This demonstrates that row-level contention is observable and can dominate request processing time.

The lock timer measures the duration of the `SELECT ... FOR UPDATE` statement, including the database round trip. It does not isolate the time spent waiting for the lock itself.

Client-side tail latency is affected by scheduling and concurrent load, so server-side duration and lock timing are more useful for interpreting this experiment.

---

## 31. Observability tests, mutation testing and coverage

### 31.1. Repeated observability tests

Command:

```powershell
uv run pytest tests/test_observability.py --count=10 -q
```

Result:

```text
190 passed in 41.55s
```

The observability test suite passed ten repetitions without failures.

### 31.2. Observability mutation testing

Command:

```powershell
uv run python bench/mutation_check.py obs
```

Result:

```text
baseline: all tests pass

=== summary (obs): 5 of 5 killed ===
```

All five observability mutations were detected:

| Mutation | Killing test coverage |
|---|---|
| Route label uses raw path | Access log fields, rejection context, context isolation, route metrics, unknown-path cardinality |
| Request context is not cleared | Rejection context and context isolation |
| Metrics endpoint ignores its token | Metrics token protection |
| Rejections are not counted | Rejection counter |
| Lock timing is not observed | Row-lock timing test |

No observability mutation survived.

The API mutation suite also previously killed all 11 API/BOLA mutations.

### 31.3. Full test suite and coverage

Command:

```powershell
uv run pytest --cov=ledger --cov-report=term-missing -q
```

Result:

```text
355 passed in 127.65s

TOTAL    1147    90    92%
```

Coverage summary:

| Component | Coverage |
|---|---:|
| `api/errors.py` | 100% |
| `api/schemas.py` | 100% |
| `api/observability.py` | 97% |
| `logging_config.py` | 100% |
| `metrics.py` | 97% |
| `main.py` | 100% |
| `services/holds.py` | 100% |
| `services/transfers.py` | 99% |
| `services/reversals.py` | 98% |

Overall coverage is 92%, with 1,147 statements and 90 uncovered statements.

### 31.4. Conclusion

The observability implementation is covered by repeated tests and mutation testing.

The tests verify:

- structured access log fields and request context isolation;
- bounded route labels;
- error and rejection metrics;
- optional authentication for `/metrics`;
- row-lock duration instrumentation;
- HTTP metrics and in-progress request tracking;
- connection pool metrics.

All 355 tests pass, all five observability mutations are killed, and total project coverage is 92%.



## 32. Uniform Load — 100 RPS Baseline

**Workload:** k6 constant-arrival-rate scenario, 100 requests per second, 60 seconds per run.

Three consecutive runs were performed against the Ledger API on port 8001.

| Metric | Run 1 | Run 2 | Run 3 |
|---|---:|---:|---:|
| Actual RPS | 91.31 | 96.99 | 99.25 |
| Requests | 5,643 | 5,925 | 5,982 |
| p50 latency | 582.90 ms | 336.83 ms | 189.79 ms |
| p95 latency | 3,404.32 ms | 1,256.92 ms | 614.38 ms |
| p99 latency | 5,192.33 ms | 2,028.64 ms | 929.68 ms |
| Failed requests | 0 | 0 | 0 |
| Dropped iterations | 358 | 75 | 19 |

All completed HTTP requests succeeded. However, latency varied considerably between runs. The third run approached the configured latency targets (`p95 < 500 ms`, `p99 < 1000 ms`), but did not meet the p95 target.

**Conclusion:** 100 RPS is close to the observed saturation boundary. The results do not establish 100 RPS as a stable production capacity because the repeated runs showed significant latency variation and dropped iterations.
### 32.1 Uniform Load — Capacity Check (20–100 RPS)

To narrow down the capacity boundary, additional uniform open-model tests were performed at 20, 40, 60 and 80 RPS. Each run lasted 40 seconds.

| Target RPS | Actual RPS | p95 latency | p99 latency | Dropped iterations | Failed requests |
|---:|---:|---:|---:|---:|---:|
| 20 | 19.90 | 39.91 ms | 102.61 ms | 0 | 0 |
| 40 | 39.70 | 41.12 ms | 97.53 ms | 0 | 0 |
| 60 | 59.58 | 39.88 ms | 59.52 ms | 0 | 0 |
| 80 | 79.33 | 214.47 ms | 393.49 ms | 0 | 0 |

All four runs completed without HTTP failures or dropped iterations. The 80 RPS run remained within the target p95 latency of less than 500 ms.

**Conclusion:** 80 RPS is the highest tested uniform load that met both the p95 latency target and the no-dropped-iterations criterion. The exact capacity boundary between 80 and 100 RPS remains unmeasured.

## 33. Uniform Load — Saturation Ladder

The constant-arrival-rate workload was increased to identify the point where the service could no longer keep up with scheduled arrivals.

| Target RPS | Actual RPS | p50 | p95 | p99 | Failed | Dropped |
|---:|---:|---:|---:|---:|---:|---:|
| 100 (Run 3) | 99.25 | 189.79 ms | 614.38 ms | 929.68 ms | 0 | 19 |
| 150 | 98.43 | 1,887.64 ms | 3,703.25 ms | 5,152.16 ms | 0 | 1,910 |
| 200 | 86.50 | 2,104.40 ms | 4,656.01 ms | 6,419.30 ms | 0 | 4,336 |
| 300 | 89.73 | 2,016.24 ms | 3,949.51 ms | 5,152.24 ms | 0 | 8,271 |
| 400 | 86.67 | 2,215.68 ms | 3,065.41 ms | 4,634.50 ms | 0 | 12,399 |

At 150 RPS and above, actual throughput stopped increasing and remained below the scheduled arrival rate. Latency increased substantially, and dropped iterations grew with the target rate.

During the three 100 RPS baseline runs, the database connection pool reached its configured capacity of 20 connections. This is evidence of pool saturation during those runs, although it does not by itself establish the sole cause of request latency.

The highest tested uniform load meeting the latency and no-loss criteria was 80 RPS. At 100 RPS, latency targets were exceeded and dropped iterations occurred. The exact saturation boundary between 80 and 100 RPS remains unmeasured.

CPU and memory utilization were not captured during these runs and are therefore not reported.

## 34. Hot Account — Contention Under Open Load

The hot-account scenario directs concurrent transfers through a shared source account, increasing contention on the same account row.

| Target RPS | Actual RPS | p50 | p95 | p99 | Failed | Dropped |
|---:|---:|---:|---:|---:|---:|---:|
| 100 | 54.29 | 3,344.46 ms | 3,738.11 ms | 8,388.07 ms | 0 | 1,615 |
| 200 | 54.18 | 3,286.34 ms | 4,278.68 ms | 10,660.48 ms | 0 | 5,620 |
| 300 | 50.43 | 3,467.10 ms | 4,364.39 ms | 9,969.12 ms | 0 | 9,756 |

Throughput remained around 50–54 RPS despite increasing the target arrival rate. Tail latency remained high, and dropped iterations increased substantially.

This behavior is consistent with contention around a shared account, where concurrent operations must serialize access to the same account state.

The hot-account results are materially worse than the uniform workload results. They demonstrate that workload distribution has a significant impact on observed throughput.

For comparison, the closed-loop strategy benchmark is documented separately in Section 15.

## 35. Traffic Spike — Recovery and Overload Behavior

The spike scenario used the following arrival-rate stages:

1. 30 RPS for 20 seconds.
2. Ramp up to 250 RPS over 5 seconds.
3. Hold 250 RPS for 30 seconds.
4. Ramp down to 30 RPS over 5 seconds.
5. Hold 30 RPS for 30 seconds.

| Metric | Result |
|---|---:|
| Completed HTTP requests | 5,124 |
| Actual average RPS | 44.20 |
| p50 latency | 1,980.40 ms |
| p95 latency | 2,522.96 ms |
| p99 latency | 4,016.15 ms |
| Failed requests | 30 (0.585%) |
| Dropped iterations | 5,275 |

k6 also reported insufficient VUs during the high-arrival-rate stage. The configured maximum of 200 VUs was reached, preventing additional iterations from starting.

The failed requests were associated with connection timeouts reported by k6. The server-side Prometheus report recorded successful HTTP responses for the requests it observed; client-side connection failures and server-side request metrics therefore represent different observations.

A recovery latency measurement after the spike was not preserved as a numerical result. No recovery time is claimed.

**Conclusion:** the service did not sustain the configured 250 RPS spike. The scenario exposed both latency degradation and load-generator iteration drops.

## 36. Data Integrity and Monitoring Verification

After the load tests, the reconciliation command was executed:

```powershell
uv run python -m ledger.cli reconcile
```

The reconciliation completed successfully:

- Accounts checked: 1,202
- Transfers checked: 45,645
- Entries checked: 91,290
- Execution time: 0.54 seconds
- Snapshot consistency: all checks performed on one database snapshot

All reconciliation invariants passed:

- Account balances match ledger entries.
- Account balances equal the running sum of entries.
- Every transfer sums to zero.
- Regular accounts are non-negative.
- Reversals mirror their original transfers.
- Transfers have corresponding entries.
- Audit records match transfers.
- Held balances match active holds.
- Available balances are non-negative.
- Captured holds match their entries.
- Hold and void operations do not create ledger entries.
- Total ledger balance is zero.

The monitoring stack was also verified:

- Prometheus successfully scraped the Ledger metrics endpoint.
- Grafana loaded the provisioned Ledger dashboard.
- The dashboard exposed request rates, latency, errors, lock timing, connection pool utilization, and in-progress requests.

The complete test suite passed:

```text
358 passed in 142.02s
```

**Final result:** all reconciliation invariants remained valid after the load tests, and the complete automated test suite passed. The performance experiments identified an observed saturation boundary near 100 RPS for uniform traffic and lower throughput for the hot-account workload.

**Measurement limitations:** CPU and memory utilization were not captured. Numerical post-spike recovery time was not preserved. Performance figures should be interpreted as results from this specific local test environment, not as production capacity guarantees.


## 37. Rate limiter under load

The token-bucket rate limiter was tested with the following configuration:

- Rate: 50 requests/second
- Burst: 100 requests
- Offered load: 200 iterations/second
- Duration: 40 seconds
- Scenario: `limited`

Results:

| Metric | Result |
|---|---:|
| Completed iterations | 7,718 |
| Actual request rate | 193.99 RPS |
| Accepted transfers | 2,071 |
| Rate-limited responses | 5,647 |
| HTTP failures | 0 |
| Dropped iterations | 283 |
| Client p95 latency | 1.51 s |
| Client p99 latency | 2.43 s |

All checks passed:
- Responses were either HTTP 201 or HTTP 429.
- Rate-limited responses included `Retry-After`.
- Successful transfer responses were not idempotency replays.

Server-side metrics recorded 2,152 HTTP 201 responses and 5,518 HTTP 429 responses. Small differences from k6 counters are possible because the measurements use different collection windows.

Reconciliation after the test passed all 12 checks:
- 2,572 transfers
- 5,144 entries
- `RECONCILIATION OK`

The test confirms that the limiter rejects excess traffic without producing HTTP errors or breaking ledger invariants. The configured refill rate is 50 tokens/second, but the initial burst allows additional requests; this is not a strict fixed 50-request-per-second ceiling.

## 38. cProfile under load

The API was profiled with `bench/profile_server.py` during two workloads. Each profiling window lasted 30 seconds.

### Uniform workload

k6 configuration:
- Scenario: `uniform`
- Offered rate: 50 RPS
- Duration: 25 seconds

Client results:
- Completed requests: 1,248
- Actual rate: 49.96 RPS
- HTTP failures: 0
- Dropped iterations: 3
- p95 latency: 767.23 ms
- p99 latency: 1.12 s

Profile distribution:

| Component | Share |
|---|---:|
| Event-loop idle wait | 42.8% |
| Built-in functions | 13.5% |
| Python standard library | 9.5% |
| SQLAlchemy | 9.4% |
| FastAPI | 3.8% |
| asyncpg | 2.4% |
| Ledger application code | 1.5% |
| Starlette | 1.0% |
| Uvicorn | 0.6% |

### Hot-account workload

k6 configuration:
- Scenario: `hot`
- Offered rate: 50 RPS
- Duration: 25 seconds

Client results:
- Completed requests: 1,251
- Actual rate: 50.03 RPS
- HTTP failures: 0
- Dropped iterations: 0
- p50 latency: 25.92 ms
- p95 latency: 229.49 ms
- p99 latency: 1.82 s

Profile distribution:

| Component | Share |
|---|---:|
| Event-loop idle wait | 44.7% |
| Built-in functions | 12.9% |
| Python standard library | 9.6% |
| SQLAlchemy | 8.7% |
| FastAPI | 3.5% |
| asyncpg | 2.2% |
| Ledger application code | 1.4% |
| Starlette | 1.0% |
| Uvicorn | 0.5% |

The hot profile's top functions included `WSASend` (2.7%), `greenlet.switch` (1.6%), `_run_once` (1.5%), and SQLAlchemy/asyncpg execution functions.

Neither profile showed one dominant CPU-heavy function inside Ledger application code. Database access and network I/O were visible contributors. These profiles do not establish a definitive system bottleneck.

The profiling runs are diagnostic observations, not direct before/after performance comparisons. Profiling overhead and workload variability should be considered.

## 39. SQL statement reduction

Two SQL optimizations were introduced and measured with deterministic query-count tests.

- **V0:** baseline implementation.
- **A:** update both account balances in one SQL statement.
- **B:** additionally insert the transfer and its two entries in one SQL statement using a CTE.

Statement counts per operation:

| Operation | V0 | A | B |
|---|---:|---:|---:|
| Service transfer | 8 | 7 | 6 |
| Service idempotency replay | 2 | 2 | 2 |
| API transfer | 10 | 9 | 8 |
| API idempotency replay | 4 | 4 | 4 |

For a successful transfer, the changes reduce the number of SQL statements from 8 to 6 at the service layer and from 10 to 8 at the API layer.

The optimizations remove two database round trips from the successful transfer path. Idempotency replay query counts remain unchanged.

## 40. Performance comparison of SQL optimizations

The benchmark sequence was V0 → A → B → V0 repeat, using the same prepared database and workload configuration.

Client-side k6 results:

| Scenario | Version | Actual RPS | p95 | p99 | Dropped iterations |
|---|---|---:|---:|---:|---:|
| Uniform 80 | V0 first | 80.20 | 57.09 ms | 401.14 ms | 0 |
| Uniform 80 | A | 79.50 | 871.06 ms | 1.42 s | 26 |
| Uniform 80 | B | 80.10 | 375.90 ms | 709.38 ms | 7 |
| Uniform 80 | V0 repeat | 80.23 | 491.99 ms | 645.07 ms | 1 |
| Uniform 150 | V0 first | 97.05 | 3.90 s | 5.57 s | 2,007 |
| Uniform 150 | A | 99.44 | 3.64 s | 4.77 s | 1,920 |
| Uniform 150 | B | 105.36 | 3.60 s | 4.87 s | 1,692 |
| Uniform 150 | V0 repeat | 115.31 | 3.13 s | 4.12 s | 1,279 |
| Hot 200 | V0 first | 62.60 | 3.95 s | 8.31 s | 5,334 |
| Hot 200 | A | 64.64 | 3.18 s | 6.77 s | 5,267 |
| Hot 200 | B | 80.67 | 2.76 s | 8.95 s | 4,630 |
| Hot 200 | V0 repeat | 59.12 | 3.85 s | 8.46 s | 5,438 |

All benchmark runs had zero HTTP failures and 100% response checks.

### Interpretation

The results show substantial run-to-run variability. The repeated V0 run was significantly slower than the first V0 run at uniform 80 RPS, while at uniform 150 RPS it was faster than all optimized versions.

At uniform 150 RPS, B achieved higher throughput and fewer dropped iterations than the first V0 run, but the repeated V0 result prevents attributing this improvement conclusively to the SQL changes.

At hot 200 RPS, B achieved higher throughput and lower p95 latency than both V0 runs and A. However, p99 latency remained high, and lock waits were still significant.

The deterministic query-count tests provide clear evidence that the optimizations reduce SQL statement counts. The load tests suggest possible performance benefits, especially under hot-account contention, but do not establish a stable percentage improvement.

## 41. Hot-account contention

The hot-account scenario directs concurrent transfers through a shared source account, increasing contention on the same account row.

The 200 RPS open workload produced the following client-side results:

| Version | Actual RPS | p50 | p95 | p99 | Dropped iterations |
|---|---:|---:|---:|---:|---:|
| V0 first | 62.60 | 2.71 s | 3.95 s | 8.31 s | 5,334 |
| A | 64.64 | 2.81 s | 3.18 s | 6.77 s | 5,267 |
| B | 80.67 | 2.17 s | 2.76 s | 8.95 s | 4,630 |
| V0 repeat | 59.12 | 2.92 s | 3.85 s | 8.46 s | 5,438 |

All requests that received an HTTP response passed the status and non-replay checks. HTTP failures were zero.

The database connection pool reached its configured maximum of 20 connections during these saturated runs. The number of in-progress requests also reached approximately 200.

Lock-wait measurements were substantial under hot-account contention. For example:
- V0 first: mean 168.7 ms, p95 242.1 ms.
- A: mean 160.7 ms, p95 288.0 ms.
- B: mean 204.7 ms, p95 340.1 ms.
- V0 repeat: mean 181.5 ms, p95 301.9 ms.

These measurements include the SQL execution duration around `SELECT ... FOR UPDATE`, including database round-trip time; they are not a pure measurement of time spent waiting for a row lock.

B improved throughput and p95 latency in this particular comparison, but its p99 and lock-wait results were not consistently better. The repeated V0 run also demonstrates environmental variability.

The results confirm that a shared hot account is a substantially more demanding workload than uniform transfers. They do not prove that row locking is the only source of saturation; connection-pool and request-queue contention may also contribute.

## 42. Additional experiments and limitations

### cProfile

The API was profiled under both uniform and hot-account workloads. The profiles showed time spent in event-loop waiting, Python runtime functions, SQLAlchemy, asyncpg, and network I/O.

No single CPU-heavy function in Ledger application code dominated the profiles.

### Database pool size

A separate controlled comparison of different database pool sizes was not performed. The benchmark results therefore do not establish an optimal pool size.

### Multiple workers

A controlled multi-worker comparison was not performed. The recorded load tests should be treated as single-worker observations.

### CPU utilization

A reliable CPU measurement synchronized with the load-test window was not captured. The available Docker CPU snapshot was taken after a test and included unrelated active containers, so it cannot be used to attribute CPU consumption to Ledger.

### General limitations

- The open-load tests reached the configured maximum of 200 VUs in saturated scenarios.
- Prometheus histogram and `increase()` values may differ from k6 client counters because of scrape-window boundaries and histogram bucket estimation.
- The repeated V0 runs showed substantial environmental variation.
- No exact saturation boundary between 80 and 100 RPS was measured in a dedicated fine-grained test.
- The benchmark results describe the tested local environment and should not be treated as production capacity guarantees.


## 43. Final validation: repeatability and test coverage

After implementing rate limiting and SQL query optimizations, the focused tests and the complete test suite were run to verify correctness and test stability.

### 43.1. Repeatability of rate limiter and SQL query count tests

Command:

```powershell
uv run pytest tests/test_ratelimit.py tests/test_query_count.py --count=10 -q
```

Result:

```text
220 passed in 33.90s
```

The rate limiter and SQL query count tests passed across 10 repeated runs.

This confirms that the focused tests produce consistent results across repeated executions.

### 43.2. Full test suite and coverage

Command:

```powershell
uv run pytest --cov=ledger --cov-report=term-missing -q
```

Result:

```text
380 passed in 129.71s
```

Coverage summary:

| Metric | Result |
|---|---:|
| Total statements | 1198 |
| Missed statements | 95 |
| Total coverage | 92% |

Selected module coverage:

| Module | Coverage |
|---|---:|
| `ratelimit.py` | 100% |
| `api/errors.py` | 100% |
| `api/schemas.py` | 100% |
| `services/holds.py` | 100% |
| `api/observability.py` | 97% |
| `services/transfers.py` | 97% |
| `services/reversals.py` | 98% |
| `api/deps.py` | 74% |
| `cli.py` | 59% |

The coverage report identifies the remaining untested statements by file and line number. The overall coverage is 92%; individual modules have different coverage levels.

### 43.3. Conclusion

Final validation completed successfully:

- All 220 repeated focused test executions passed.
- All 380 tests in the full suite passed.
- Overall code coverage reached 92%.
- The rate limiter implementation has 100% coverage.
- The optimized transfer service has 97% coverage.

No test failures were reported in either run.

These results provide final test evidence for the rate limiter, SQL query optimizations, and the complete Ledger test suite.

## 44. Docker image size and build performance

### 44.1. Runtime image size

Docker images were built from the same multi-stage Dockerfile using the `runtime` target.

| Image | Disk usage | Content size |
|---|---:|---:|
| `double-entry-ledger-app` | 278 MB | 65.4 MB |
| `double-entry-ledger-migrate` | 278 MB | 65.4 MB |

Both images use the same runtime target and therefore have identical reported sizes.

### 44.2. Image layer inspection

The runtime image history showed:

- Python virtual environment: 72.6 MB.
- Application source and migrations: approximately 118 KB.
- Runtime base image: Python 3.12 slim on Debian Bookworm.
- Build tooling is excluded from the runtime stage.

The application runs as a dedicated non-root user (`UID/GID 10001`).

### 44.3. Build performance

| Scenario | Duration |
|---|---:|
| Initial full image build | approximately 12 min 17 s |
| Rebuild without changes (cached) | 4.91 s |

The cached rebuild confirms that Docker layer caching is effective for an unchanged build context.

These are local measurements, not build-time guarantees.

## 45. Container startup performance

Startup measurements were collected locally using Docker Compose.

| Scenario | Duration |
|---|---:|
| Start existing containers | 5.63 s |
| Recreate application and migration containers using existing images | 6.12 s |

The recreation test removed and recreated only the application and migration containers. The PostgreSQL container and its named volume were preserved.

Observed startup sequence during recreation:

- PostgreSQL became healthy.
- Alembic migrations completed successfully.
- The API container started.

This is not a fully cold-start measurement: images and PostgreSQL data were already present.

## 46. Container smoke test and integrity validation

The container smoke test was executed against the locally running Compose stack.

### 46.1. API and functional checks

All 15 smoke-test checks passed:

- Operator CLI creates an API client.
- Health endpoint responds successfully.
- OpenAPI endpoint responds successfully.
- Two accounts can be created.
- A transfer can be created.
- An idempotent retry returns the stored transfer.
- Reusing an idempotency key with a different payload is rejected.
- An invalid API key is rejected.
- Account statement endpoint returns entries.
- A transfer can be reversed.
- A hold can be created and captured.
- A separate hold can be created and voided.

### 46.2. Post-startup validation

After recreating the application and migration containers:

- Health endpoint returned `{"status": "ok"}`.
- Reconciliation completed successfully.
- 13 accounts, 1,110 transfers, and 2,214 entries were checked.
- All 12 reconciliation checks passed.
- Total account balance remained zero.

### 46.3. Conclusion

The containerized Ledger application passed the local smoke test and post-startup reconciliation.

The results validate the Docker runtime configuration, automatic migrations, API functionality, and preservation of ledger invariants after application container recreation.

The measurements describe one local environment and should not be treated as production performance benchmarks.
