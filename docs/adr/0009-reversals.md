# 0009. Reversals (storno)

Status: accepted

## Context
Entries are immutable (ADR 0002), so a mistaken transfer cannot be edited or
deleted. It has to be undone by adding new entries.

## Decision
`services.reversals.reverse_transfer` creates a new transfer of kind `reversal`
with `reverses_transfer_id` pointing at the original and one mirrored entry
(opposite amount) per original entry. Inside one transaction:
1. claim the idempotency key (the hash of a reversal request differs from the hash
   of any transfer, so a key cannot be reused across operations);
2. lock the original transfer row with `FOR UPDATE`, which serializes reversals of
   the same transfer;
3. lock the affected accounts in ascending id order, like a normal transfer;
4. reject the request if a regular account would go negative;
5. write the reversal, update the balances in SQL, write the mirrored entries,
   store the response and commit.

Only a transfer of kind `transfer` that belongs to the calling client can be
reversed. A transfer of another client is reported as not found. The database
backs the rules with `UNIQUE (reverses_transfer_id)` and the check that a
reversal has a reference and nothing else has.

## Consequences
- A reversal fails with `InsufficientFunds` when the receiver has already spent the
  money; the transfer stays in place until the funds return.
- A second reversal of the same transfer fails with `AlreadyReversed` (HTTP 409).
- A reversal cannot be reversed; the correction is a new transfer.
- The reversal holds the transfer row lock and account locks until commit; normal
  transfers never lock existing transfer rows, so no new lock cycle appears.
- The ownership check covers reversals only; the full ownership model comes with
  authentication (stage 5).
- A local sequential benchmark (`n=1000`, three runs) measured
  reversal throughput at 60–62 tx/s, compared with 82–88 tx/s
  for ordinary transfers. Median reversal latency was 14.90–15.20 ms,
  compared with 10.53–10.90 ms for transfers.
- Concurrent reversal and reconciliation tests passed 20 repeated runs:
  80 passed in 74.29 s. This validates the tested concurrency scenarios,
  but does not prove the absence of all possible concurrency issues.

## Alternatives considered
- Allowing negative balances after a reversal: contradicts the account constraint.
- Deleting or editing the original: contradicts ADR 0002.
- Checking for an existing reversal without locking the original: two concurrent
  reversals would both pass the check and one would fail on the unique constraint
  with a database error instead of a domain error.
