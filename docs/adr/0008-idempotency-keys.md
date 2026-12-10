# 0008. Idempotency keys

Status: accepted

## Context
A client that loses the connection cannot know whether a transfer was applied,
so it retries. Without protection a retry moves the money twice. The unique
constraint on `transfers (client_id, idempotency_key)` already prevents a second
transfer, but it answers the retry with a database error instead of the result
of the first request.

## Decision
`services.transfers.transfer` claims the key first, inside the transfer
transaction: `INSERT INTO idempotency_keys ... ON CONFLICT DO NOTHING`.
- If the insert succeeds, the request owns the key and proceeds.
- If a concurrent transaction holds the same key, the insert waits until it
  commits or rolls back. After a commit the request reads the stored response
  and returns it with `replayed = True`; after a rollback it owns the key.
- The key is claimed before the account rows are locked, so a waiting duplicate
  holds no account locks and cannot join a lock cycle.
- A SHA-256 hash of the request body (source, destination, amount) is stored
  with the key. The same key with a different body raises
  `IdempotencyKeyReused` (HTTP 409).
- The response is stored in the same transaction as the transfer. Only successful
  results are stored; a business error rolls the key back, so a retry runs again.
- The unique constraint on `transfers` stays as a second line of defence.

## Consequences
- Retrying a request is safe, including 20 simultaneous identical requests.
- A replay returns the balances of the first execution, not the current ones.
- Failed requests are not remembered: a retry after a rejected transfer may succeed.
- Keys are never deleted; a cleanup job is needed later.
- Validation errors (non-positive amount, same account) are raised before the key
  is claimed.
- The `Idempotency-Key` HTTP header will be added with the endpoint (stage 5).

## Alternatives considered
- Check first, then insert: two concurrent requests both pass the check.
- Storing error responses too: more state, and a retry after topping up an account
  would keep failing.
- Advisory locks per key: extra mechanism; the unique index already serializes.
- An external store (Redis): another component outside the transaction, so the key
  and the transfer could disagree after a crash.
