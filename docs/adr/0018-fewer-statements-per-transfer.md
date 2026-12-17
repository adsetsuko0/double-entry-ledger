# 0018. Fewer SQL statements per transfer

Status: accepted

## Context
A transfer ran 8 SQL statements (claim the idempotency key, lock the accounts, insert the
transfer, two balance updates, insert the entries, store the response, write the audit
row), 10 through the API. Each is a round trip and work for SQLAlchemy, and all but the
first two run while the account rows are locked, which limits throughput on a hot account
(docs/benchmarks.md, section 15).

## Decision
Two changes, each measured on its own (docs/benchmarks.md, sections 39-41):
- A: both balances are updated by one `UPDATE ... WHERE id IN (...)` with a `CASE` on the
  amount sign; the rows are already locked in ascending id order, so ordering and safety do
  not change.
- B: the transfer row and both entries are written by one statement (a CTE that inserts the
  transfer and an `INSERT ... SELECT` into entries), after the balances are updated, so the
  `balance_after` values are known.
The number of statements per operation is pinned by `tests/test_query_count.py`.

## Consequences
- Statements per transfer: 8 -> 6 (API: 10 -> 8); statements while the rows are locked:
  6 -> 4 (plus the COMMIT).
- Parameters inside the `VALUES` list need explicit casts, otherwise PostgreSQL infers `text`.
- The helper that wrote entries no longer exists; the two tests that injected a failure
  after the balances were updated patch `_write_transfer`.
- Not merged: the response storage and the audit row (two statements) stay separate: the
  audit row is verified by reconciliation and tested as an independent step.
- Not changed: the lookups of the API key and of account ownership (two statements per API
  request).

## Alternatives considered
- Computing `balance_after` in Python from the locked rows: removes the `RETURNING` but
  moves the balance arithmetic out of SQL, which the earlier design avoided.
- A stored procedure for the whole transfer: fewer round trips, but business logic moves into
  the database and is harder to test and review.
- A second worker process: raises the ceiling if one core is the limit, but metrics and the
  rate limiter are per process (see ADR 0017).
