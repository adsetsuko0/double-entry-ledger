# 0015. Observability: structured logs and Prometheus metrics

Status: accepted

## Context
Until now the service said nothing about itself: unexpected errors left no trace, a slow
request could not be explained, and the cost of waiting for row locks (the bottleneck
measured in docs/benchmarks.md, section 15) was invisible outside a benchmark.

## Decision
- **Logs:** structlog writes one JSON object per line to stdout. A pure ASGI middleware
  writes one "wide" line per request (`http_request`): method, route template, concrete
  path (truncated), status, duration, request id. Code that knows more binds it to the
  logging context during the request: `client_id` (authentication), `operation`,
  `transfer_id`, `hold_id`, `replayed` (the API layer) and `error_code` (the error
  handlers), so the same line answers "who did what". The request id comes from the
  existing context variable that the audit log also uses. Amounts, idempotency keys and
  API keys are never logged. `/health` and `/metrics` are not logged.
- **Unexpected errors** are logged once, with the traceback, inside the middleware (the
  request id is still known there); the client still gets the generic 500 body.
- **Metrics** (`prometheus_client`, default registry, `GET /metrics`): requests by
  method, route template and status; request duration histogram; requests in progress;
  committed money operations by operation and replay flag; rejected requests by error
  code; the duration of the statement that locks account rows, by operation; database
  pool use (checked out, idle, capacity). Labels are bounded: route templates and fixed
  names only, unknown paths become `unmatched`.
- `/metrics` is hidden from OpenAPI and can be protected by `METRICS_TOKEN` (bearer).
- The service must run with one worker: the registry is per process.

## Consequences
- Every request is explainable from one log line; counters and histograms are cheap to
  scrape. The cost is measured in docs/benchmarks.md (section 29).
- "Lock wait" is the duration of the `SELECT ... FOR UPDATE` statement, so it includes
  the round trip to the database; the share of real waiting cannot be separated.
  Row locks of idempotency keys and of the original transfer row (reversals) are not timed.
- Writing to stdout is synchronous and runs in the event loop thread: a slow stdout
  slows requests.
- Counters restart with the process; several workers would need multiprocess mode.
- Only the application logs are structured; uvicorn keeps its own format.
- No tracing yet (OpenTelemetry is planned), no log shipping.

## Alternatives considered
- Standard `logging` with a JSON formatter: context variables and per-request fields are
  clumsier.
- `BaseHTTPMiddleware`: runs the endpoint in another task, so context bound in the
  endpoint would not reach the log line, and it adds overhead.
- A ready-made instrumentator library: less control over the route label and one more
  dependency.
- Labelling metrics with account or client ids: unbounded cardinality.
- Separate log lines for business events: three lines per request instead of one, and
  the joins are left to the reader.


## Performance evaluation

The observability implementation was evaluated using the local HTTP benchmark and a separate row-lock contention benchmark. Detailed results are documented in [Benchmark sections 29–31](../benchmarks.md).

The HTTP benchmark compared the Stage 5 baseline against Stage 6 with metrics enabled and with metrics plus JSON access logging. Three runs were performed per configuration. A second baseline measurement was taken at the end of the session to estimate local environment drift.

No consistent latency regression attributable to observability was measurable under the tested workload. The differences between the two baseline measurements show that local environment variation is significant enough that small performance differences should not be interpreted as improvements or regressions.

The JSON access log averaged approximately 300 bytes per request in the tested workload.

The row-lock benchmark confirmed that contention on a shared account can dominate request duration. Under the hot-account workload, the measured lock statement duration accounted for approximately 92% of mean server request duration, compared with approximately 5% for disjoint accounts.

The lock timer measures the complete `SELECT ... FOR UPDATE` statement duration, including the database round trip. It does not isolate database lock waiting time.

The observability test suite passed ten repetitions (190 test executions), all five observability mutations were killed, and the full test suite passed with 92% overall coverage.
