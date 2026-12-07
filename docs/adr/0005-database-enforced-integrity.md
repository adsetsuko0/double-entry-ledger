# 0005. Database-enforced integrity

Status: accepted

## Context
Application code can contain bugs, and other tools (manual SQL, scripts)
can write to the database directly. Ledger invariants must hold regardless.

## Decision
Invariants are enforced by PostgreSQL itself: CHECK and UNIQUE constraints,
an immutability trigger on `entries` (UPDATE, DELETE, TRUNCATE), and a
deferred constraint trigger that requires entries of a transfer to sum to
zero per currency at COMMIT.

## Consequences
- Invalid data cannot be stored, even by a buggy service or manual SQL.
- Each inserted entry costs one extra query at COMMIT (measured in
  docs/benchmarks.md, section 2).
- A transfer with no entries passes the zero-sum check; the service layer
  must reject it.
- Superusers can bypass triggers (`session_replication_role`); production
  application roles must not be superusers.

## Alternatives considered
- Checks only in application code: bypassed by bugs and manual SQL.
- Statement-level checks: PostgreSQL constraint triggers must be row-level.
