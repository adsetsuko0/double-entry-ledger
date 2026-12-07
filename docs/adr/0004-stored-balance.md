# 0004. Balance stored on the account

Status: accepted

## Context
A balance can be computed as the sum of entries on every read, or stored
as a ready value.

## Decision
The balance is stored in `accounts.balance` and updated in the same
transaction that inserts the entries. The constraint
`CHECK (allow_negative OR balance >= 0)` prevents a regular account from
going negative. System accounts (for example, "external world") are
marked `allow_negative = true`. A separate reconciliation job verifies
that each balance equals the sum of the account's entries.

## Consequences
- Reading a balance is instant.
- There is a risk of the balance diverging from the entries, which is why
  reconciliation and tests are required.

## Alternatives considered
- Balance as `SUM(entries)` computed on the fly: slow on large histories,
  and making the "never negative" check atomic is harder.
