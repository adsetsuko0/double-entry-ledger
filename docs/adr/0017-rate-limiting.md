# 0017. Rate limiting

Status: accepted

## Context
One client that sends requests faster than the service can handle them degrades the
service for everyone: the load test of day 17 (docs/benchmarks.md, sections 33-35) showed the service saturating under a single-worker workload and every request costs several database round trips.

## Decision
- A token bucket per API client: the bucket holds up to `RATE_LIMIT_BURST` tokens and refills
  at `RATE_LIMIT_PER_SECOND` tokens per second; a request takes one token. A request without
  a token gets `429` with the usual error body (`rate_limited`) and a `Retry-After` header
  (whole seconds, at least 1).
- The limiter runs inside the authentication dependency, so it covers every `/v1` operation
  and runs before the request body is validated and before any money logic: invalid
  requests and replays cost a token, and a rejected request touches nothing but the
  authentication lookup.
- State is in the memory of the process; the clock is monotonic. It is off by default
  (`RATE_LIMIT_ENABLED=false`) so that existing benchmarks stay comparable.
- Rejections are counted by the existing `ledger_rejected_requests_total{code="rate_limited"}`
  and appear in the access log as `error_code`.

## Consequences
- With several workers every process has its own buckets, so the effective limit is the
  configured one times the number of workers (the metrics registry has the same limit).
- Requests with a missing or invalid key are not limited: they cannot be attributed to a
  client, and each costs one database lookup. A flood of such requests needs a limit at the
  network edge.
- A restart resets all buckets. Memory usage grows with the number of distinct authenticated clients; expired buckets are not currently evicted.
- All operations cost the same one token, although a transfer is far more expensive than a
  read.
- Measured in docs/benchmarks.md, section 37: the accepted rate matches
  `burst + rate x time` and no rejected request created a transfer.

## Alternatives considered
- A fixed window counter: allows twice the rate around a window boundary.
- Limiting by IP address: shares a limit between clients behind one address and needs trust
  in proxy headers.
- A shared store (Redis) for exact limits across workers: one more component to run and to
  fail; deferred.
- Limiting at a gateway only: outside this repository, and cannot count per client.
