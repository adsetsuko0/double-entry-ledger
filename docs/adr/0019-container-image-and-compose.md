# ADR 0019: Container Image and Docker Compose Deployment

- **Status:** Accepted
- **Date:** 2026-12-18

## Context

The Ledger service previously required a locally configured Python environment, a running PostgreSQL instance, and manual database migrations.

A reproducible container-based setup is needed to simplify local startup, make deployment configuration explicit, and verify the runtime environment in CI.

## Decision

### Container image

- Use a multi-stage Docker build.
- Use Python 3.12 slim as the runtime base image.
- Use `uv` in the builder stage to install locked production dependencies.
- Exclude development dependencies, tests, benchmarks, and local configuration from the runtime image.
- Run the application as a non-root user (`UID/GID 10001`).
- Use a read-only root filesystem and drop Linux capabilities in the application container.
- Run one Uvicorn worker per container.

### Docker Compose

- Provide PostgreSQL, a one-shot Alembic migration service, and the Ledger API.
- Start the API only after PostgreSQL is healthy and migrations complete successfully.
- Expose the API on `127.0.0.1:8001`, PostgreSQL on `5433`.
- Keep Prometheus and Grafana behind the `monitoring` Compose profile.
- Persist PostgreSQL data in a named volume.

### CI

- Build the Docker images in GitHub Actions.
- Start the Compose stack and run the container smoke test.
- Print container logs on failure.
- Remove containers and volumes after the CI job.

## Consequences

### Positive

- Local startup uses a single Compose command.
- Database migrations run automatically before the API starts.
- Runtime dependencies are isolated from build and development tooling.
- The API runs without root privileges and with a restricted filesystem.
- Container startup and API behavior are tested in CI.

### Trade-offs

- The application container uses one worker; horizontal scaling requires an explicit deployment strategy.
- The API is bound to localhost by default and is intended for local development.
- The in-process rate limiter remains per-process.
- PostgreSQL data persists in a named volume and is not removed by ordinary `docker compose down`.

## Validation

- Docker image builds successfully.
- The API container runs as UID/GID 10001.
- The application root filesystem is read-only.
- Health and OpenAPI endpoints respond successfully.
- The smoke test covers account creation, transfers, idempotency, reversal, holds, and reconciliation.
- Database reconciliation passes all 12 checks after container recreation.
- A cached Docker build completes in approximately 4.9 seconds.
- Recreating the application and migration containers with existing images and database volume takes approximately 6.1 seconds.

These timings are local measurements and are not deployment performance guarantees.
