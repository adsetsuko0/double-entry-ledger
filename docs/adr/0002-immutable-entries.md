# 0002. Immutable entries

Status: accepted

## Context
If an entry can be modified or deleted, it is impossible to prove what
actually happened.

## Decision
`UPDATE` and `DELETE` on the `entries` table are forbidden at the database
level (a trigger raises an exception). Mistakes are corrected with a
reversal: a new transfer with mirrored entries and a reference to the
original.

## Consequences
- The full history is recoverable and auditable.
- Correcting a mistake always adds data instead of changing it.
- The table only grows, so partitioning will be needed later.

## Alternatives considered
- Protection only in application code: a bug or a manual SQL statement
  bypasses it. Rejected.
- Soft delete (a `deleted` flag): history can still be distorted. Rejected.
