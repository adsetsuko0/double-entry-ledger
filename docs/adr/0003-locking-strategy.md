# 0003. Locking strategy

Status: accepted

## Context

Concurrent debits from the same account can cause lost updates or overspending without proper synchronization. Opposite transfers A->B and B->A can deadlock if accounts are locked in inconsistent orders.

Three concurrency strategies were implemented and compared using the same benchmark scenarios: `disjoint`, `hot`, and `opposite`, with 1, 10, and 50 clients. Each configuration was measured in three runs (see `docs/benchmarks.md`, section 15).

## Decision

Keep ordered pessimistic locking: one `SELECT ... WHERE id IN (...) ORDER BY id FOR UPDATE` per transfer, with rows locked in ascending account ID order and balances changed in SQL.

The benchmark showed that pessimistic locking performed best under contention. In the hot-account scenario with 50 clients, it achieved 150.3 tx/s, compared with 41.2 tx/s for optimistic locking and 34.7 tx/s for `SERIALIZABLE`. In the opposite-transfer scenario with 50 clients, it achieved 193.3 tx/s, compared with 77.1 tx/s and 56.2 tx/s respectively.

Pessimistic locking required no retries in these measured scenarios, while both alternatives incurred substantial retry overhead.

## Consequences

- No application-level retries are needed on the normal pessimistic-locking path; concurrent operations involving the same account wait for its row lock.
- A hot account remains a throughput bottleneck. With 50 clients in the hot scenario, pessimistic locking achieved 150.3 tx/s, with p95 latency of 1143.26 ms and p99 latency of 1899.16 ms.
- Acquiring account locks in ascending ID order prevents deadlocks between transfers that follow this protocol. In the opposite-transfer benchmark (`bench/deadlock_demo.py`, docs/benchmarks.md section 10), ordered locking produced 0 deadlocks in 2,000 transfers in each of 3 runs, versus a median of 982 (49.1%) when two separate row locks were taken in argument order.
- All 81 benchmark runs (27 configurations × 3 runs) passed the invariant checks, including runs where the alternative strategies exhausted their retry budgets.
- The selected strategy favors predictable behavior under contention over avoiding locks entirely.

## Alternatives considered

- **Optimistic locking** (compare-and-set on the balances of both accounts, retrying on conflicts):
  - Hot, 50 clients: 41.2 tx/s and 14.97 retries per transfer.
  - Opposite, 50 clients: 77.1 tx/s and 6.87 retries per transfer.
  - It performed similarly to pessimistic locking under low contention, but degraded significantly when many clients competed for the same accounts.

- **`SERIALIZABLE` isolation** with retries on serialization failures:
  - Hot, 50 clients: 34.7 tx/s, 21.73 retries per transfer, and 270 operations gave up after exhausting the retry budget.
  - Opposite, 50 clients: 56.2 tx/s, 17.88 retries per transfer, and 118 operations gave up after exhausting the retry budget.
  - It preserved the checked invariants but introduced substantial retry overhead under contention.

- Both alternatives were measured with the same statements and ascending update order. The optimistic variant checks both rows it read.

## Measurement notes

Results are based on three benchmark runs per configuration using a closed-loop workload. They describe the benchmark implementation and test environment, not a universal performance ranking or a production throughput guarantee.

`gave_up` is the total number of operations that did not complete after exhausting the configured retry budget across three runs. It does not indicate an invariant violation.

The benchmark results support choosing ordered pessimistic locking for the current Ledger workload. Other workloads or database configurations may produce different results.
