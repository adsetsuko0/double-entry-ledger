# 0006. Entry currency must match the account currency

Status: accepted

## Context
The zero-sum trigger checks sums per currency, but nothing prevented an entry
in EUR from being posted to a USD account, which would corrupt its balance.

## Decision
A composite foreign key `entries (account_id, currency)` references
`accounts (id, currency)`, backed by `UNIQUE (id, currency)` on accounts.

## Consequences
- An entry in a different currency than its account is rejected by the database.
- Insert cost grows slightly (measured in docs/benchmarks.md, section 3).

## Alternatives considered
- A trigger comparing currencies: more code and slower than a declarative key.
- Checking only in the service layer: bypassed by manual SQL.
