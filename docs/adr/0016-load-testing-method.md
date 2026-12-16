# 0016. Load testing method

Status: accepted

## Context
The strategy benchmarks (docs/benchmarks.md, section 15) are closed-loop: every client
waits for its answer before sending the next request, so the offered load adapts to the
service and never exceeds what it can serve. They cannot show what happens when requests
arrive faster than the service can handle them, which is what a real client population does.

## Decision
- Load is generated with k6 (a pinned Docker image) through HTTP, with arrival-rate
  executors: `constant-arrival-rate` for the uniform and hot scenarios and
  `ramping-arrival-rate` for the spike. Iterations start on schedule whether or not earlier
  ones finished, so measured latency includes queueing. When k6 runs out of virtual users it
  drops iterations and reports `dropped_iterations`; that, a growing p95 or 5xx responses
  mark saturation.
- Scenarios: `uniform` (every client uses its own two accounts), `hot` (all requests debit
  one account), `spike` (a short jump from a low to a high rate).
- Data is prepared by `bench/k6_prepare.py` with real transfers from a system account, so
  the ledger is consistent and reconciliation runs after the load.
- Every run uses a unique run id in its idempotency keys and checks that no response is a
  replay; a replayed request would measure the idempotency cache instead of a transfer.
- Server-side numbers (request duration, account lock wait, pool use, rejections) are read
  from Prometheus by `bench/prom_report.py`; client-side numbers come from k6.
- The thresholds in the script (p95 < 500 ms, p99 < 1 s, failures < 1%) are targets used to
  judge a run; a failed threshold is a result, not a script error.
- The server runs with one worker and JSON logs written to a file, as in section 29.

## Consequences
- k6, the server, PostgreSQL, Prometheus and Grafana share one machine (Docker on WSL2), so
  absolute numbers are only comparable with each other; the load generator also uses CPU.
- One uvicorn worker uses one core, which may set the ceiling before PostgreSQL does.
- Server-side quantiles are histogram estimates (the buckets are wide above 100 ms), while
  k6 quantiles are computed from the measured requests.
- The server listens on all interfaces during a run so that containers can reach it; do
  this only on a trusted network.

## Alternatives considered
- Closed-loop clients only: hide queueing and saturation.
- A Python load generator: competes with the server for the same interpreter-bound CPU and
  makes coordinated omission easy to introduce.
- Running k6 natively: needs an installation; the container is reproducible.
