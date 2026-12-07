# Ledger

![CI](https://github.com/adsetsuko0/double-entry-ledger/actions/workflows/ci.yml/badge.svg)

Double-entry ledger service built with FastAPI and PostgreSQL: atomic
transfers, idempotency, immutable entries, safe under concurrency.

**Status:** work in progress.

## Quick start

```bash
uv sync
cp .env.example .env        # PowerShell: Copy-Item .env.example .env
docker compose up -d
uv run uvicorn ledger.main:app --reload
```

API docs: http://127.0.0.1:8000/docs

## Documentation

- Architecture decisions: [docs/adr](docs/adr)
- Schema draft: [docs/schema-draft.md](docs/schema-draft.md)
