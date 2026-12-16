from __future__ import annotations

import contextlib
import os
import subprocess
import sys
from collections.abc import AsyncGenerator, AsyncIterator, Iterator

import asyncpg
import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from testcontainers.community.postgres import PostgresContainer

from ledger.api import deps
from ledger.db.session import get_session
from ledger.main import app


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    """Start a real PostgreSQL 16 and apply all migrations once per test run."""
    container = PostgresContainer("postgres:16", driver="asyncpg").with_command(
        "postgres -c max_connections=300"
    )
    with container as pg:
        url = pg.get_connection_url()
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            check=True,
            env={**os.environ, "DATABASE_URL": url},
        )
        yield url


@pytest.fixture
async def conn(database_url: str) -> AsyncIterator[asyncpg.Connection[asyncpg.Record]]:
    """A connection inside a transaction that is rolled back after each test."""
    connection = await asyncpg.connect(
        database_url.replace("postgresql+asyncpg://", "postgresql://")
    )
    tx = connection.transaction()
    await tx.start()
    try:
        yield connection
    finally:
        await tx.rollback()
        await connection.close()


@pytest.fixture
async def session(database_url: str) -> AsyncIterator[AsyncSession]:
    """An SQLAlchemy session rolled back after each test."""
    engine = create_async_engine(database_url)

    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()

            session_factory = async_sessionmaker(
                bind=connection,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            )

            try:
                async with session_factory() as db_session:
                    yield db_session
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()


@pytest.fixture
async def session_factory(database_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Real sessions with real commits; tables are wiped after each test."""
    engine = create_async_engine(database_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        # Triggers are disabled only for cleanup (TRUNCATE on entries is forbidden).
        await connection.execute(text("SET LOCAL session_replication_role = replica"))
        await connection.execute(
            text(
                "TRUNCATE entries, transfers, idempotency_keys, accounts, api_clients "
                "RESTART IDENTITY CASCADE"
            )
        )
    await engine.dispose()


@pytest.fixture
async def concurrent_factory(database_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """Sessions for parallel tests: the pool is larger than the number of tasks."""
    engine = create_async_engine(database_url, pool_size=110, max_overflow=0)
    yield async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.execute(text("SET LOCAL session_replication_role = replica"))
        await connection.execute(
            text(
                "TRUNCATE entries, transfers, idempotency_keys, accounts, api_clients "
                "RESTART IDENTITY CASCADE"
            )
        )
    await engine.dispose()


@contextlib.asynccontextmanager
async def api_client(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[httpx.AsyncClient, None]:
    async def override() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_session] = override
    # raise_app_exceptions=False: a crash becomes the 500 response a real client would see
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client
    finally:
        app.dependency_overrides.pop(get_session, None)


@pytest.fixture
async def api(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[httpx.AsyncClient]:
    async with api_client(session_factory) as client:
        yield client


@pytest.fixture
async def api_concurrent(
    concurrent_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[httpx.AsyncClient]:
    async with api_client(concurrent_factory) as client:
        yield client


@pytest.fixture(autouse=True)
def no_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The limiter is off in tests unless a test installs its own."""
    monkeypatch.setattr(deps, "limiter", None)
