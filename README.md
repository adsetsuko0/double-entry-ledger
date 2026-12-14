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

Requirements: Python 3.12+, uv and Docker Desktop.

```powershell
uv sync
Copy-Item .env.example .env
docker compose up -d
uv run uvicorn ledger.main:app --reload
```

Open the API documentation:

http://127.0.0.1:8000/docs

Health check:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
```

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

Available endpoints:

- `POST /v1/accounts`, `GET /v1/accounts/{id}`
- `POST /v1/transfers`, `GET /v1/transfers/{id}`
- `POST /v1/transfers/{id}/reversal`

API behavior:

- Authenticate with an API key using the `Authorization: Bearer <key>` header.
- Every state-changing request requires an `Idempotency-Key` header. Repeating
  a request with the same key and payload returns the stored result with
  `Idempotent-Replayed: true`.
- Reusing an idempotency key with a different payload is rejected.
- A client can access only its own accounts and transfers. Requests for another
  client's objects return the same `404` response as requests for missing objects.
- System accounts are not accessible through the client API.
- Errors use a consistent response shape:
  `{"error": {"code": "...", "message": "..."}}`.
- Request IDs are included for request correlation; they are not idempotency keys.

### Current limitations

- API keys are created per client and shown only once. The database stores their
  SHA-256 hashes, not the plaintext keys.
- The current implementation supports one API key per client. Key rotation and
  revocation are not implemented.
- There is no application-level rate limiting.
- Account ownership cannot be transferred through the API.
- Account creation does not support idempotency.
- IDs are sequential and should not be treated as secrets or authorization tokens.
- Demo funding is an administrative CLI operation, not a public API endpoint.
- This is a portfolio project, not a production-ready banking system.

### Results

The benchmark ran 81 runs: 27 configurations (3 scenarios × 3 client counts × 3 strategies), 3 repetitions each.

With 50 clients competing for a hot account:

- Pessimistic: **150.3 tx/s**
- Optimistic: 41.2 tx/s
- Serializable: 34.7 tx/s

With 50 clients performing opposite transfers:

- Pessimistic: **193.3 tx/s**
- Optimistic: 77.1 tx/s
- Serializable: 56.2 tx/s

With disjoint accounts and 50 clients, all three strategies performed similarly, between 902.8 and 919.6 tx/s.

All 81 runs passed their invariant checks.

### Decision

Ordered pessimistic locking was selected as the default concurrency strategy.

It performed best under contention, required no retries in the measured hot and opposite scenarios, and provides a straightforward way to avoid deadlocks between transfers by acquiring locks in a consistent order.

Full methodology, measurements and limitations are documented in [docs/benchmarks.md](docs/benchmarks.md). The decision record is available in [docs/adr/0003-locking-strategy.md](docs/adr/0003-locking-strategy.md).

## Known limitations

- Uses a single PostgreSQL instance; no sharding or replication.
- Accounts, transfers and reversals are exposed through HTTP; holds and statements are
  not exposed yet. No rate limiting, key rotation or revocation; one key per client.
- Ids are sequential and guessable (ownership checks make this harmless).
- Account creation is not idempotent.
- Holds, reversals, the audit log and the reconciliation command are not exposed
  through HTTP endpoints yet. Holds have no expiry and no partial capture; a capture
  cannot be reversed.
- Idempotency keys are not cleaned up automatically. Replays return the original result, including the balances recorded by the first execution.
- The concurrency benchmark does not include idempotency or insufficient-funds checks. Accounts are funded so that the funds check does not affect the comparison.
- Benchmark results come from one Windows machine running Docker on WSL2. They are useful for comparing strategies under the same conditions, not as production throughput guarantees.
- The development database user is a superuser (Docker default), so the integrity triggers can be bypassed in development; production should use a restricted application role.

## Documentation

- [Architecture Decision Records](docs/adr)
- [Schema draft](docs/schema-draft.md)
- [Benchmark methodology and results](docs/benchmarks.md)

## License

Not licensed yet. All rights reserved.
