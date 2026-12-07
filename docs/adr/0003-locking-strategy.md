# 0003. Locking strategy

Status: provisional (to be revisited in stage 3)

## Context
Concurrent debits from the same account cause a race condition, and
opposite transfers A->B and B->A can cause a deadlock.

## Decision
A transfer transaction runs `SELECT ... FOR UPDATE` on both accounts in
strictly ascending id order. The balance is checked after the locks are
acquired.

## Consequences
- Races are eliminated: debits on one account are queued.
- Deadlocks are eliminated by a single global lock order.
- A "hot" account becomes a bottleneck (to be measured with k6).

## Alternatives considered (to be benchmarked in stage 3)
- Optimistic locking (row version + retry on conflict).
- `SERIALIZABLE` isolation with retry on serialization failure.
