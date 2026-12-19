# Ledger

![CI](https://github.com/adsetsuko0/double-entry-ledger/actions/workflows/ci.yml/badge.svg)

A double-entry ledger service built with Python, FastAPI and PostgreSQL. It provides atomic transfers, idempotent request handling, immutable financial entries and concurrency-safe balance updates.

**Version:** 0.1.0

## Features

- **Double-entry bookkeeping:** every transfer creates balanced debit and credit entries whose sum is zero.
- **Atomic transfers:** account balances, transfer records and ledger entries are updated in one database transaction.
- **Concurrency safety:** account rows are locked in ascending ID order to prevent lost updates and reduce deadlock risk.
- **Idempotency:** repeated requests with the same key return the original result; reusing a key with a different request body is rejected.
- **Immutable financial history:** ledger entries cannot be updated or deleted; corrections are performed through reversals.
- **Funds holds:** reserve funds, capture them into completed transfers or release them through void operations.
- **Account statements:** cursor-based pagination over account transaction history.
- **Reconciliation:** consistency checks between account balances, transfers, entries and holds.
- **API security:** API key authentication and account ownership enforcement.
- **Rate limiting:** per-client token bucket with HTTP 429 responses.
- **Observability:** structured JSON logs, Prometheus metrics and a Grafana dashboard.
- **Testing:** property-based, integration and concurrency tests against PostgreSQL.
- **Performance evaluation:** benchmarks for locking strategies, SQL optimizations and load scenarios.

## Tech stack

- **Language:** Python 3.12+
- **API:** FastAPI, Pydantic v2, pydantic-settings
- **Database:** PostgreSQL 16
- **Data access:** SQLAlchemy 2.x (async), asyncpg
- **Migrations:** Alembic
- **Testing:** pytest, pytest-asyncio, Hypothesis, testcontainers
- **Code quality:** Ruff, Pyright
- **Containerization:** Docker, Docker Compose
- **Observability:** Prometheus, Grafana, structlog
- **Load testing:** k6
- **CI/CD:** GitHub Actions

## Architecture

Ledger is a modular monolithic application. The HTTP API, business logic and database access are separated into distinct layers.

```mermaid
flowchart TD
    Client[API Client] --> API[FastAPI]
    API --> Auth[Authentication and Ownership Checks]
    Auth --> Services[Ledger Services]
    Services --> DB[(PostgreSQL)]

    Services --> Idempotency[Idempotency Handling]

    DB --> Accounts[Accounts]
    DB --> Transfers[Transfers]
    DB --> Entries[Immutable Ledger Entries]
    DB --> Holds[Funds Holds]
    DB --> Audit[Audit Log]

    Migrations[Alembic Migrations] --> DB

    API --> Logs[Structured Logging]
    API --> Metrics[Prometheus Metrics]
    Metrics --> Prometheus[Prometheus]
    Prometheus --> Grafana[Grafana Dashboard]
```

The application uses PostgreSQL transactions to preserve financial invariants. Account rows are locked in a consistent order during money operations, and ledger entries are immutable.

Monitoring is provided through Prometheus and Grafana.

## Quick start

Requirements: Docker Desktop with Docker Compose.

### Start the application

Copy the example environment file:

```powershell
Copy-Item .env.example .env
```

Build and start the application:

```powershell
docker compose up -d --build
```

Docker Compose starts PostgreSQL, applies Alembic migrations and starts the Ledger API.

The API is available at:

- **API:** http://127.0.0.1:8001
- **Swagger UI:** http://127.0.0.1:8001/docs
- **OpenAPI schema:** http://127.0.0.1:8001/openapi.json
- **Health check:** http://127.0.0.1:8001/health

Check application health:

```powershell
Invoke-RestMethod http://127.0.0.1:8001/health
```

Expected response:

```json
{
  "status": "ok"
}
```

### Start monitoring (optional)

Prometheus and Grafana are available through the monitoring Compose profile:

```powershell
docker compose --profile monitoring up -d
```

- **Grafana:** http://127.0.0.1:3000
- **Prometheus:** http://127.0.0.1:9090

Open the **Ledger overview** dashboard in Grafana.

### Stop the application

```powershell
docker compose down
```

PostgreSQL data is preserved in a named Docker volume.

To remove the database volume as well:

```powershell
docker compose down -v
```

**Warning:** `docker compose down -v` permanently deletes the local database volume and its data.

## Guarantees and invariants

What the system promises, and what enforces it.

- **Entries are immutable.** Database triggers reject UPDATE, DELETE and TRUNCATE operations on entries. Corrections are made by creating new entries, not by editing financial history.
- **Every transfer sums to zero per currency.** A deferred constraint trigger validates this at transaction commit.
- **Regular accounts never go negative.** A database CHECK constraint (`allow_negative OR balance >= 0`) is combined with an explicit funds check in the service layer.
- **Entry and account currencies must match.** Enforced by a composite foreign key.
- **Transfers are atomic.** Account updates, transfer records, entries and the idempotency response are written in one transaction. Errors cause a rollback.
- **Concurrent transfers are safe.** Both account rows are locked in ascending ID order using `SELECT FOR UPDATE`. This prevents lost updates and deadlocks between transfers following the same locking protocol.
- **Retries do not duplicate transfers.** Idempotency keys return the stored result of the first successful request. Reusing the same key with a different request body is rejected. A unique database constraint on `(client_id, key)` backs this behavior.
- **Mistakes are corrected by reversals.** A reversal is a new transfer with mirrored entries linked to the original; history is never edited. It is idempotent, cannot be applied twice and fails if the receiver already spent the money. A sequential benchmark of 1,000 reversals completed at a median throughput of 62 tx/s, with p95 latency of 21.95 ms.
- **The ledger can verify itself.** `uv run python -m ledger.cli reconcile` runs 12 checks on one consistent snapshot, including balances against entries, running balances, zero sums, reversals, audit rows and holds. It exits with code 1 on any violation. On 1,000,000 entries it took a median of 3.34 s over three runs. Injected corruption of a balance, a running balance and an entry amount was detected.
- **Money can be reserved first.** Holds reserve funds in `accounts.held`, making them unavailable for transfers and reversals. Each hold can be captured or voided only once, enforced through service-layer validation, database constraints and triggers.
- **Every financial operation leaves an immutable audit trail.** The audit record captures who initiated the operation, when it happened, its idempotency key and request ID. It is written in the same database transaction as the operation, with consistency verified by reconciliation.
- **Clients are isolated.** Every account and transfer is reachable only with its owner's API key. Foreign and missing objects give identical 404 answers. This is verified by authorization tests and mutation testing.
- **Statements are stable under writes.** Keyset pagination by entry ID means new entries do not shift pages already read. The query uses an index on `(account_id, id)`.

Evidence includes concurrency tests, property-based tests against a model, mutation testing and benchmark results.

## Concurrency strategy comparison

Three strategies were implemented and compared:

- **Pessimistic locking:** `SELECT ... FOR UPDATE`, with account rows locked in ascending ID order.
- **Optimistic locking:** compare-and-set balance updates, with retries on conflicts.
- **Serializable isolation:** PostgreSQL SERIALIZABLE transactions, with retries on serialization failures.

The benchmark covers three scenarios:

- **Disjoint:** clients operate on separate accounts.
- **Hot:** all clients debit the same system account.
- **Opposite:** clients perform transfers between shared accounts.

Detailed methodology and measurements are available in [Benchmark results](docs/benchmarks.md).

## HTTP API

Interactive documentation: http://127.0.0.1:8001/docs

The API uses Bearer token authentication and requires an idempotency key for every state-changing request.

### Create an API client

Create a client and an API key using the operator CLI:

```powershell
docker compose exec -T app python -m ledger.cli create-client --name demo
```

The API key is displayed only once. Save it securely.

### Example: create an account

```bash
curl -s -X POST http://127.0.0.1:8001/v1/accounts \
  -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"currency":"USD"}'
```

### Example: fund an account

Funding is an administrative CLI operation:

```powershell
docker compose exec -T app python -m ledger.cli fund --account-id 1 --amount 100000
```

### Example: create a transfer

```bash
curl -s -X POST http://127.0.0.1:8001/v1/transfers \
  -H "Authorization: Bearer $KEY" \
  -H "Idempotency-Key: demo-1" \
  -H "Content-Type: application/json" \
  -d '{"from_account_id":1,"to_account_id":2,"amount":2500}'
```

Amounts are represented as integer minor currency units.

### Account statements

Statements are returned newest first, ordered by entry ID. Pagination uses an opaque cursor. Follow `next_cursor` until it is `null`.

First page:

```bash
curl -s "http://127.0.0.1:8001/v1/accounts/1/entries?limit=50&kind=transfer" \
  -H "Authorization: Bearer $KEY"
```

Next page:

```bash
curl -s "http://127.0.0.1:8001/v1/accounts/1/entries?limit=50&cursor=$CURSOR" \
  -H "Authorization: Bearer $KEY"
```

Statement query parameters:

- `limit`: page size (1–200, default 50).
- `cursor`: opaque pagination cursor returned as `next_cursor`.
- `kind`: filter by entry kind (`transfer`, `reversal` or `capture`).
- `created_from`: inclusive lower bound; must include a timezone.
- `created_to`: exclusive upper bound; must include a timezone.

### Available endpoints

| Method | Endpoint | Description |
|---|---|---|
| GET | `/v1/accounts` | List your accounts |
| GET | `/v1/accounts/{id}` | Retrieve an account |
| GET | `/v1/accounts/{id}/entries` | Retrieve an account statement |
| POST | `/v1/accounts` | Create an account |
| POST | `/v1/transfers` | Create a transfer |
| GET | `/v1/transfers/{id}` | Retrieve a transfer |
| POST | `/v1/transfers/{id}/reversal` | Reverse a transfer |
| POST | `/v1/holds` | Create a hold |
| POST | `/v1/holds/{id}/capture` | Capture a hold |
| POST | `/v1/holds/{id}/void` | Void a hold |
| GET | `/v1/holds/{id}` | Retrieve a hold |

### API behavior

- Authenticate with an API key using the `Authorization: Bearer <key>` header.
- Every state-changing request requires an `Idempotency-Key` header.
- Repeating a request with the same key and payload returns the stored result with `Idempotent-Replayed: true`.
- Reusing an idempotency key with a different payload is rejected.
- A client can access only its own accounts, transfers and holds. Requests for another client's objects return the same 404 response as requests for missing objects.
- System accounts are not accessible through the client API.
- Errors use a consistent response shape:

```json
{
  "error": {
    "code": "...",
    "message": "..."
  }
}
```

- Request IDs are included for request correlation; they are not idempotency keys.

### OpenAPI schema

The OpenAPI schema is committed as [docs/openapi.json](docs/openapi.json).

Regenerate it with:

```powershell
uv run python -m ledger.cli export-openapi --out docs/openapi.json
```

### API limitations

- API keys are created per client and shown only once. The database stores their SHA-256 hashes, not the plaintext keys.
- The current implementation supports one API key per client. Key rotation and revocation are not implemented.
- Account ownership cannot be transferred through the API.
- Account creation does not support idempotency.
- IDs are sequential and should not be treated as secrets or authorization tokens.
- Demo funding is an administrative CLI operation, not a public API endpoint.
- This is a portfolio project, not a production-ready banking system.

## Observability

The number of SQL statements per request is pinned by tests in `tests/test_query_count.py`.

### Structured logging

The application writes one structured JSON log line per HTTP request to stdout.

Configure logging with:

- `LOG_LEVEL`: minimum log level.
- `LOG_JSON=false`: use a human-readable console format instead of JSON.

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

Set `METRICS_TOKEN` to require a Bearer token. Do not expose this endpoint publicly without appropriate access controls.

Available metrics:

- `ledger_http_requests_total{method,route,status}` — HTTP request count.
- `ledger_http_request_duration_seconds` — HTTP request duration histogram.
- `ledger_http_requests_in_progress` — requests currently being processed.
- `ledger_operations_total{operation,replayed}` — committed money operations, including idempotent replays.
- `ledger_rejected_requests_total{code}` — rejected requests grouped by error code.
- `ledger_lock_wait_seconds{operation}` — duration of the SQL statement that locks account rows, including the database round trip.
- `ledger_db_pool_checked_out` — checked-out database connections.
- `ledger_db_pool_idle` — idle database connections.
- `ledger_db_pool_capacity` — configured database connection pool capacity.

Run the application with a single worker. The Prometheus registry is process-local and is not configured for multi-worker aggregation.

## Monitoring and load tests

Prometheus and Grafana run in Docker Compose under the monitoring profile. Their ports are bound to localhost.

Start monitoring:

```powershell
docker compose --profile monitoring up -d
```

- **Prometheus:** http://localhost:9090 — the Ledger scrape target must be UP.
- **Grafana:** http://localhost:3000 — open the **Ledger overview** dashboard, provisioned from `monitoring/grafana/dashboards/ledger.json`.
- **Grafana admin password:** `GRAFANA_ADMIN_PASSWORD` (defaults to `admin`).

Load tests use k6 in Docker with open arrival-rate scenarios: uniform, hot and spike.

**Warning:** data preparation resets the local database configured by `DATABASE_URL`. Run it only against a disposable local database.

Prepare the test data:

```powershell
uv run python bench/k6_prepare.py
```

Run a uniform load scenario:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File bench/k6/run.ps1 -Scenario uniform -Rate 100
```

After the test, check ledger consistency:

```powershell
docker compose exec -T app python -m ledger.cli reconcile
```

The reconciliation command verifies that ledger invariants still hold after the load test.

Methodology and results:

- [Load testing methodology (ADR 0016)](docs/adr/0016-load-testing-method.md)
- [Benchmark results](docs/benchmarks.md)

## Rate limiting

The API uses a token bucket per API client, stored in process memory. Rate limiting is disabled by default.

Configuration:

- `RATE_LIMIT_ENABLED=true`: enable rate limiting.
- `RATE_LIMIT_PER_SECOND`: token refill rate.
- `RATE_LIMIT_BURST`: bucket capacity.

A client exceeding the limit receives HTTP 429 with a `Retry-After` header and the usual error body (`rate_limited`).

Every authenticated `/v1` request costs one token, including invalid requests and idempotent replays. Requests without a valid API key are not limited.

The limiter is process-local. Running multiple workers multiplies the effective limit.

## Known limitations

- Uses a single PostgreSQL instance; no sharding or replication.
- Rate limiting is per process and disabled by default. Requests with missing or invalid keys are not limited.
- IDs are sequential and guessable; ownership checks enforce access control.
- Account creation is not idempotent.
- Key rotation and revocation are not implemented; one API key per client.
- Idempotency keys are not cleaned up automatically. Replays return the original result, including the balances recorded by the first execution.
- The concurrency benchmark does not include idempotency or insufficient-funds checks. Accounts are funded so that the funds check does not affect the comparison.
- Benchmark results come from one Windows machine running Docker on WSL2. They are useful for comparing strategies under the same conditions, not as production throughput guarantees.
- The development database user is a superuser (Docker default), so integrity triggers can be bypassed in development. Production should use a restricted application role.
- Metrics are per process; run one worker. There is no distributed tracing yet, and logs go to stdout only.
- The `/metrics` endpoint is unauthenticated unless `METRICS_TOKEN` is set.
- Load-test numbers come from one machine where the load generator, single-worker server, PostgreSQL and monitoring stack share the CPU.
- Monitoring ports are bound to localhost and Grafana allows anonymous read-only access. Do not expose the stack publicly without changing these settings.

## Documentation

- [Architecture Decision Records](docs/adr/README.md)
- [Database schema draft](docs/schema-draft.md)
- [Benchmark methodology and results](docs/benchmarks.md)
- [OpenAPI schema](docs/openapi.json)

## License

This project is licensed under the [MIT License](LICENSE).
