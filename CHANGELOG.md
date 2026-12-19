# Changelog

All notable changes to this project are documented in this file.

## [0.1.0] - 2026-12-19

Initial release.

### Added
- Double-entry ledger built with FastAPI and PostgreSQL.
- Account management and balance tracking.
- Transfers with atomic database transactions.
- Idempotency support for state-changing API requests.
- Concurrency-safe account locking and deadlock prevention.
- Immutable ledger entries and transfer reversals.
- Funds reservation through holds, capture and void operations.
- Account statements with cursor-based pagination.
- Reconciliation checks for ledger consistency.
- Per-client token bucket rate limiting.
- Structured JSON logging and Prometheus metrics.
- Grafana dashboard and k6 load-testing scenarios.
- Docker multi-stage build and Docker Compose setup.
- Automated database migrations on container startup.
- Container smoke tests and CI integration.
- Architecture Decision Records and benchmark documentation.
