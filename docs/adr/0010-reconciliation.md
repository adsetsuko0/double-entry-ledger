# 0010. Reconciliation

Status: accepted

## Context
Triggers and constraints reject many invalid writes, but not every inconsistency:
a lost update leaves each transfer balanced while the account balance no longer
equals the sum of its entries (docs/benchmarks.md, section 5), and a transfer
without entries passes the zero-sum trigger. Data can also be changed by someone
with elevated privileges. The ledger needs a way to verify itself.

## Decision
`services.reconciliation.reconcile` runs seven checks on one snapshot
(`REPEATABLE READ, READ ONLY`, so concurrent transfers cannot produce false alarms):
1. every account balance equals the sum of its entries;
2. `balance_after` of every entry equals the running sum of the account's entries;
3. the entries of every transfer sum to zero in each currency;
4. no regular account is negative;
5. every reversal cancels its original transfer account by account;
6. every transfer and reversal has entries;
7. the sum of all balances is zero.

Each check returns the number of violations and a limited sample. The command
`uv run python -m ledger.cli reconcile` prints the report and exits with 1 when
anything is wrong.

## Consequences
- Corruption that bypasses triggers is detected. Tests and benchmarks verify
detection of modified account balances, incorrect balance_after values,
modified entry amounts, and transfers without entries.
- Reconciliation was benchmarked locally with 1,001 accounts:
    50,000 transfers / 100,000 entries: median 0.38 s (3 runs).
    500,000 transfers / 1,000,000 entries: median 3.13 s (3 runs).
- The check on `balance_after` assumes every unit of money entered through
  transfers (no opening balances written directly).
- Reconciliation reports problems and does not repair them.
- Holds (stage 4, day 13) will need their own checks.

## Alternatives considered
- Running the checks in `READ COMMITTED` with one statement each: concurrent writes
  could show a state that never existed and raise false alarms.
- Relying on triggers only: they do not cover lost updates or empty transfers.
- A background job that repairs balances: hides bugs; detection comes first.



## Update (stage 4, day 13)
Five checks were added, 12 in total: every transfer has a matching audit row; the
held amount of every account equals the sum of its active holds; the available
balance of regular accounts is non-negative; every captured hold moved exactly its
amount; hold and void transfers have no entries. `transfers_have_entries` now also
covers captures.
