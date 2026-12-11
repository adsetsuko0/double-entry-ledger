# 0011. Audit log

Status: accepted

## Context
Entries are immutable, but they say nothing about who asked for an operation, when,
with which idempotency key and in which request. Support and security reviews need
that trail, and it must not be possible to edit it silently.

## Decision
Every successful operation that creates a transfer row (transfer, reversal,
hold, capture, void) inserts exactly one row into `audit_log` in the same
database transaction. The row records the client, action, transfer id,
idempotency key, request id, actor (`api` or `agent`) and a small JSON object
with operation parameters.

`request_id` and `actor` come from context variables. The HTTP layer sets
them per request; services only read them. The table is append-only:
triggers reject UPDATE, DELETE and TRUNCATE. `transfer_id` is unique.
Reconciliation verifies that every transfer has a matching audit row.


## Consequences
- An operation and its audit row commit or roll back together.
- Replays and rejected requests write nothing.
- Each successful operation performs one additional audit insert. Its
  end-to-end cost is included in the service and holds benchmarks in
  `docs/benchmarks.md`; the audit insert overhead was not measured separately.
- Anyone with elevated database privileges can bypass the triggers; reconciliation
  detects missing or inconsistent audit rows afterwards.
- The `agent` actor prepares the MCP extension (operations started by an AI agent).

## Alternatives considered
- Logging to files or an external system: can disagree with the database after a
  crash, and cannot be verified by reconciliation.
- A separate transaction for the audit row: an operation could succeed without its
  trail, or the reverse.
- Passing `request_id` as a parameter of every service function: noisy signatures.
