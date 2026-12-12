# 0012. Holds

Status: accepted

## Context
Card-like payments reserve the money first and move it later. A reservation must
protect the funds from other spending, and settle exactly once.

## Decision
`accounts.held` stores the amount reserved by active holds; the available balance is
`balance - held`, and `CHECK (allow_negative OR balance - held >= 0)` enforces it.
A `holds` table stores source, destination, currency, amount and status (`active`,
`captured`, `voided`). Composite foreign keys keep the hold currency equal to the
currency of both accounts; a trigger forbids deleting a hold, changing its terms
or touching a settled hold.
- `create_hold`: locks both accounts in ascending id order, checks the available
  balance, increases `held`; no entries are written.
- `capture_hold`: locks the hold row, then both accounts; moves the full amount
  (balance and held decrease on the source, balance increases on the destination)
  and writes two entries.
- `void_hold`: locks the hold row and decreases `held` of the source.
All three use idempotency keys (the request hash contains the operation name, so
a key cannot be reused across operations) and write an audit row. Transfers and
reversals check the available balance, not the balance.

## Consequences
- Held money cannot be spent by transfers or reversals.
- A hold is settled once; a second capture or void fails with `HoldNotActive`.
- The hold takes both account locks because the composite foreign keys take
  key-share locks on both rows. Locking only the source could deadlock opposite
  holds; this is a theoretical risk, not experimentally reproduced. The
  `test_opposite_holds_do_not_deadlock` test passes 20 consecutive runs with
  both account locks in place.
- Lock order everywhere: idempotency key, hold or transfer row, accounts ascending.
- No expiry, no partial capture and no reversal of a capture yet.

## Alternatives considered
- Writing hold entries to a separate "reserved" account: doubles the entries and
  makes the available balance harder to read.
- Computing the held amount from `holds` at read time: slower and not enforceable
  by a CHECK constraint.
- Partial capture: more states; deferred.
