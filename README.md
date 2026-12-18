# Ledger

![CI](https://github.com/adsetsuko0/double-entry-ledger/actions/workflows/ci.yml/badge.svg)

A double-entry ledger service built with Python, FastAPI and PostgreSQL. It provides atomic transfers, idempotent request handling, immutable financial entries and concurrency-safe balance updates.

**Status:** work in progress.

## Features

- Double-entry bookkeeping: every transfer creates debit and credit entries that sum to zero.
- Atomic transfers: account balances, transfer records and entries are updated in one database transaction.
- Immutable financial history: entries cannot be updated, deleted or truncated.
- Idempotency: repeated requests with the same key return the original result; reusing a key with a different request body is rejected.
- Concurrency control: account rows are locked in ascending ID order to prevent lost updates and deadlocks between transfers following the same locking protocol.
- Property-based and concurrency tests against PostgreSQL.
- Benchmarks comparing pessimistic locking, optimistic locking and `SERIALIZABLE` isolation.

## Tech stack

- Python 3.12+
- FastAPI
- Pydantic v2 and pydantic-settings
- PostgreSQL 16
- SQLAlchemy 2.0 (async) and asyncpg
- Alembic
- pytest, pytest-asyncio, Hypothesis and testcontainers
- Ruff and Pyright
- Docker Compose
- GitHub Actions

## Quick start

Requirements: Docker Desktop with Docker Compose.

### Start the application

```powershell
Copy-Item .env.example .env
docker compose up -d --build
```

Docker Compose starts PostgreSQL, applies Alembic migrations, and starts the Ledger API.

The API is available at:

- API: http://127.0.0.1:8001
- Swagger UI: http://127.0.0.1:8001/docs
- OpenAPI schema: http://127.0.0.1:8001/openapi.json
- Health check: http://127.0.0.1:8001/health

Check application health:

```powershell
Invoke-RestMethod http://127.0.0.1:8001/health
```

### Start monitoring (optional)

Prometheus and Grafana are available through the `monitoring` Compose profile:

```powershell
docker compose --profile monitoring up -d
```

- Grafana: http://127.0.0.1:3000
- Prometheus: http://127.0.0.1:9090

### Stop the application

```powershell
docker compose down
```

PostgreSQL data is preserved in a named Docker volume. To remove the database volume as well, use `docker compose down -v` (this permanently deletes local database data).

## Guarantees and invariants

What the system promises, and what enforces it.

- **Entries are immutable.** Database triggers reject UPDATE, DELETE and TRUNCATE operations on `entries`. Corrections are made by creating new entries, not by editing financial history.
- **Every transfer sums to zero per currency.** A deferred constraint trigger validates this at transaction commit.
- **Regular accounts never go negative.** A database CHECK constraint (`allow_negative OR balance >= 0`) is combined with an explicit funds check in the service layer.
- **Entry and account currencies must match.** Enforced by a composite foreign key.
- **Transfers are atomic.** Account updates, transfer records, entries and the idempotency response are written in one transaction. Errors cause a rollback.
- **Concurrent transfers are safe.** Both account rows are locked in ascending ID order using `SELECT FOR UPDATE`. This prevents lost updates and deadlocks between transfers following the same locking protocol.
- **Retries do not duplicate transfers.** Idempotency keys return the stored result of the first successful request. Reusing the same key with a different request body is rejected. A unique database constraint on `(client_id, key)` backs this behavior.
- **Mistakes are corrected by reversals.** A reversal is a new transfer with mirrored
  entries linked to the original; history is never edited. It is idempotent, cannot
  be applied twice and fails if the receiver already spent the money (service,
  backed by a unique constraint). In a sequential benchmark, 1,000 reversals
  completed at a median throughput of 62 tx/s, with p95 latency of 21.95 ms.
- **The ledger can verify itself.** `uv run python -m ledger.cli reconcile` runs 12 checks
  on one consistent snapshot (balances against entries, running balances, zero sums,
  reversals, empty transfers, audit rows, held amounts and holds) and exits with 1 on any
  violation. On 1,000,000 entries it took a median of 3.34 s over three runs, and injected
  corruption of a balance, a running balance and an entry amount was detected.
- **Money can be reserved first.** Holds reserve funds in `accounts.held`,
  making them unavailable for transfers and reversals. Each hold can be
  captured or voided only once (service-layer validation, database
  constraints and triggers).
- **Every financial operation leaves an immutable audit trail.** The audit
  record captures who initiated the operation, when it happened, and its
  idempotency key and request ID. It is written in the same database
  transaction as the operation (service layer and database triggers),
  with consistency verified by reconciliation.
- **Clients are isolated.** Every account and transfer is reachable only with its
  owner's API key; foreign and missing objects give identical 404 answers (API layer,
  verified by authorization tests and a mutation check).
- **Statements are cheap at any depth and stable under writes.** Keyset pagination by
  entry id: a page costs the same however deep it is, and new entries do not shift
  pages already read (service, index `(account_id, id)`; measured in docs/benchmarks.md).

Evidence includes concurrency tests, property-based tests against a model, mutation testing and benchmark results.

## Concurrency strategy comparison

Three strategies were implemented and compared:

- **Pessimistic locking:** `SELECT ... FOR UPDATE`, with account rows locked in ascending ID order.
- **Optimistic locking:** compare-and-set balance updates, with retries on conflicts.
- **Serializable isolation:** PostgreSQL `SERIALIZABLE` transactions, with retries on serialization failures.

The benchmark covers three scenarios:

- `disjoint`: clients operate on separate accounts.
- `hot`: all clients debit the same system account.
- `opposite`: clients perform transfers between shared accounts.

## HTTP API

Interactive documentation: http://127.0.0.1:8000/docs

Start the API locally:

```bash
uv run uvicorn ledger.main:app --reload
```

Create a client and an API key (the key is shown only once), then call the API:

```bash
uv run python -m ledger.cli create-client --name demo
```

Save the generated API key in the `KEY` environment variable before making requests.

```bash
curl -s -X POST http://127.0.0.1:8000/v1/accounts \
  -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"currency":"USD"}'

uv run python -m ledger.cli fund --account-id 1 --amount 100000

curl -s -X POST http://127.0.0.1:8000/v1/transfers \
  -H "Authorization: Bearer $KEY" \
  -H "Idempotency-Key: demo-1" \
  -H "Content-Type: application/json" \
  -d '{"from_account_id":1,"to_account_id":2,"amount":2500}'
```

### Account statements

Statements are returned newest first, ordered by entry ID. Pagination uses an opaque cursor. Follow `next_cursor` until it is `null`.

```bash
# First page: up to 50 transfer entries
curl -s "http://127.0.0.1:8000/v1/accounts/1/entries?limit=50&kind=transfer" \
  -H "Authorization: Bearer $KEY"

# Next page: use the next_cursor value from the previous response
curl -s "http://127.0.0.1:8000/v1/accounts/1/entries?limit=50&cursor=$CURSOR" \
  -H "Authorization: Bearer $KEY"
```

Statement query parameters:

- `limit`: page size (1–200, default 50).
- `cursor`: opaque pagination cursor returned as `next_cursor`.
- `kind`: filter by entry kind (`transfer`, `reversal` or `capture`).
- `created_from`: inclusive lower bound; must include a timezone.
- `created_to`: exclusive upper bound; must include a timezone.

### Available endpoints

- `GET /v1/accounts` — list your accounts.
- `GET /v1/accounts/{id}` — retrieve an account.
- `GET /v1/accounts/{id}/entries` — retrieve an account statement.
- `POST /v1/accounts` — create an account.
- `POST /v1/transfers` — create a transfer.
- `GET /v1/transfers/{id}` — retrieve a transfer.
- `POST /v1/transfers/{id}/reversal` — reverse a transfer.
- `POST /v1/holds` — create a hold.
- `POST /v1/holds/{id}/capture` — capture a hold.
- `POST /v1/holds/{id}/void` — void a hold.
- `GET /v1/holds/{id}` — retrieve a hold.

### API behavior

- Authenticate with an API key using the `Authorization: Bearer <key>` header.
- Every state-changing request requires an `Idempotency-Key` header. Repeating a request with the same key and payload returns the stored result with `Idempotent-Replayed: true`.
- Reusing an idempotency key with a different payload is rejected.
- A client can access only its own accounts, transfers and holds. Requests for another client's objects return the same `404` response as requests for missing objects.
- System accounts are not accessible through the client API.
- Errors use a consistent response shape: `{"error": {"code": "...", "message": "..."}}`.
- Request IDs are included for request correlation; they are not idempotency keys.

### OpenAPI schema

The OpenAPI schema is committed as [docs/openapi.json](docs/openapi.json). Regenerate it with:

```bash
uv run python -m ledger.cli export-openapi --out docs/openapi.json
```

### Current limitations

- API keys are created per client and shown only once. The database stores their SHA-256 hashes, not the plaintext keys.
- The current implementation supports one API key per client. Key rotation and revocation are not implemented.
- Account ownership cannot be transferred through the API.
- Account creation does not support idempotency.
- IDs are sequential and should not be treated as secrets or authorization tokens.
- Demo funding is an administrative CLI operation, not a public API endpoint.
- This is a portfolio project, not a production-ready banking system.

## Observability
The number of SQL statements per request is pinned by `tests/test_query_count.py`.

### Structured logging

The application writes one structured JSON log line per HTTP request to stdout.

Configure logging with:

- `LOG_LEVEL` — minimum log level.
- `LOG_JSON=false` — use a human-readable console format instead of JSON.

Example access log:

```json
{
  "client_id": 1,
  "operation": "transfer",
  "transfer_id": 42,
  "replayed": false,
  "event": "http_request",
  "method": "POST",
  "route": "/v1/transfers",
  "path": "/v1/transfers",
  "status": 201,
  "duration_ms": 12.41,
  "level": "info",
  "timestamp": "2026-12-20T10:00:00.123456Z",
  "request_id": "demo-trace-1"
}
```

### Prometheus metrics

Metrics are exposed at `GET /metrics` in Prometheus text format.

Set `METRICS_TOKEN` to require a bearer token. Do not expose this endpoint publicly without appropriate access controls.

Available metrics:

- `ledger_http_requests_total{method,route,status}` — HTTP request count.
- `ledger_http_request_duration_seconds` — HTTP request duration histogram.
- `ledger_http_requests_in_progress` — requests currently being processed.
- `ledger_operations_total{operation,replayed}` — committed money operations, including idempotent replays.
- `ledger_rejected_requests_total{code}` — rejected requests grouped by error code.
- `ledger_lock_wait_seconds{operation}` — duration of the SQL statement that locks account rows, including the database round trip.
- `ledger_db_pool_checked_out` — checked-out database connections.
- `ledger_db_pool_idle` — idle database connections.
- `ledger_db_pool_capacity` — configured connection pool capacity.

Run the application with a single worker. The Prometheus registry is process-local and is not configured for multi-worker aggregation.


## Monitoring and load tests

Prometheus and Grafana run in Docker Compose under the `monitoring` profile. Their ports are bound to localhost. The application runs on the host and must listen on all interfaces so that containers can reach it.

```bash
docker compose --profile monitoring up -d
uv run uvicorn ledger.main:app --host 0.0.0.0 --port 8001 --no-access-log
```

- Prometheus: http://localhost:9090 — the `ledger` scrape target must be UP.
- Grafana: http://localhost:3000 — open the **Ledger overview** dashboard, provisioned from `monitoring/grafana/dashboards/ledger.json`.
- Grafana admin password: `GRAFANA_ADMIN_PASSWORD` (defaults to `admin`).

Load tests use k6 in Docker with open arrival-rate scenarios: `uniform`, `hot`, and `spike`.

**Warning:** data preparation resets the local database configured by `DATABASE_URL`. Run it only against a disposable local database.

```bash
uv run python bench/k6_prepare.py
powershell -NoProfile -ExecutionPolicy Bypass -File bench/k6/run.ps1 -Scenario uniform -Rate 100
uv run python -m ledger.cli reconcile
```

The reconciliation command verifies that ledger invariants still hold after the load test.

Methodology and results:

- [Load testing methodology (ADR 0016)](docs/adr/0016-load-testing-method.md)
- [Benchmark results](docs/benchmarks.md)

## Rate limiting

A token bucket per API client, in the memory of the process; off by default. Enable it with
`RATE_LIMIT_ENABLED=true`, `RATE_LIMIT_PER_SECOND` (refill rate) and `RATE_LIMIT_BURST`
(bucket size). A client over the limit gets `429` with a `Retry-After` header and the usual
error body (`rate_limited`). Every authenticated `/v1` request costs one token, including
invalid requests and replays. Requests without a valid key are not limited.

## Known limitations

- Uses a single PostgreSQL instance; no sharding or replication.
- Rate limiting is per process (several workers multiply the limit) and off by default; requests with a missing or invalid key are not limited.
- IDs are sequential and guessable (ownership checks enforce access control).
- Account creation is not idempotent.
- Accounts, transfers, reversals, holds and statements are exposed through HTTP. Key
rotation and revocation are not implemented; one key per client.
- Idempotency keys are not cleaned up automatically. Replays return the original result, including the balances recorded by the first execution.
- The concurrency benchmark does not include idempotency or insufficient-funds checks. Accounts are funded so that the funds check does not affect the comparison.
- Benchmark results come from one Windows machine running Docker on WSL2. They are useful for comparing strategies under the same conditions, not as production throughput guarantees.
- The development database user is a superuser (Docker default), so the integrity triggers can be bypassed in development; production should use a restricted application role.
- Metrics are per process (run one worker); there is no tracing yet and logs go to stdout
only; the `/metrics` endpoint is unauthenticated unless `METRICS_TOKEN` is set.
- Load-test numbers come from one machine where the load generator, the single-worker
server, PostgreSQL and the monitoring stack share the CPU; the monitoring ports are bound
to localhost and Grafana allows anonymous read-only access, so do not expose the stack.

## Documentation

- [Architecture Decision Records](docs/adr)
- [Schema draft](docs/schema-draft.md)
- [Benchmark methodology and results](docs/benchmarks.md)

## License

Not licensed yet. All rights reserved.
