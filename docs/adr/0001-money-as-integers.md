# 0001. Money as integers

Status: accepted

## Context
The service stores and adds up monetary amounts. Rounding errors are
unacceptable, because the entries of a transfer must sum to exactly zero.

## Decision
Amounts are stored as integers in the minor unit of the currency (cents,
kopecks) in `BIGINT` columns. The currency code (ISO 4217) is stored next
to the amount.

## Consequences
- Addition and comparison are exact, with no rounding.
- The API also accepts and returns amounts as integers in minor units.
- Currencies with a different number of decimal places will need a
  precision table (later).

## Alternatives considered
- `float`: binary representation errors (0.1 + 0.2 != 0.3). Rejected.
- `Decimal` / `NUMERIC`: exact, but requires rounding discipline across
  the whole codebase and is slower than integers. Rejected to keep the
  invariants simple.
