"""Fixtures for tests that need the real Postgres test database.

These tests never skip: if Postgres is not running they fail with a hint.
Each test gets its own throwaway schema, dropped afterwards. The search path is that
schema and then ``public``, where the ``vector`` extension lives, as it does in the
real database. Tables are always created in the test's own schema.
"""

import uuid
from collections.abc import AsyncGenerator
from urllib.parse import urlparse

import asyncpg
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.config import Settings
from app.db.migrate import load_migrations, run_migrations
from app.db.pool import (
    API_SERVER_SETTINGS,
    WORKER_SERVER_SETTINGS,
    create_pool,
    init_connection,
)


def require_test_database(dsn: str) -> str:
    """Return ``dsn`` if it names a database ending in _test, else fail loudly."""
    if not dsn:
        raise RuntimeError("TEST_DATABASE_URL is not set. Run: python -m scripts.init_env")
    database = urlparse(dsn).path.lstrip("/")
    if not database.endswith("_test"):
        raise RuntimeError(
            f"Refusing to run database tests against '{database}': "
            "TEST_DATABASE_URL must name a database ending in _test"
        )
    return dsn


@pytest.fixture(scope="session")
def test_dsn() -> str:
    return require_test_database(Settings().TEST_DATABASE_URL)


async def connect(dsn: str) -> asyncpg.Connection:
    try:
        connection = await asyncpg.connect(dsn, timeout=10)
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.fail(f"Cannot reach the test database ({exc}). Run: docker compose up -d --wait")
    await init_connection(connection)  # json/jsonb as Python values, like the app's pool
    return connection


def search_path(schema: str) -> str:
    """The test's own schema first, then ``public`` for the ``vector`` type."""
    return f"{schema},public"


@pytest.fixture
def schema_name() -> str:
    return f"t_{uuid.uuid4().hex[:12]}"


@pytest.fixture
async def conn(test_dsn: str, schema_name: str) -> AsyncGenerator[asyncpg.Connection, None]:
    """A connection whose search_path starts with a fresh, empty schema."""
    connection = await connect(test_dsn)
    # Without this the first migration would put the extension into the throwaway schema.
    await connection.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
    await connection.execute(f'CREATE SCHEMA "{schema_name}"')
    await connection.execute(f'SET search_path TO "{schema_name}", public')
    try:
        yield connection
    finally:
        await connection.execute(f'DROP SCHEMA "{schema_name}" CASCADE')
        await connection.close()


@pytest.fixture
async def db(conn: asyncpg.Connection) -> asyncpg.Connection:
    """``conn`` with every migration applied to its throwaway schema."""
    await run_migrations(conn, load_migrations())
    return conn


async def _schema_pool(
    dsn: str, schema_name: str, server_settings: dict[str, str]
) -> AsyncGenerator[asyncpg.Pool, None]:
    pool = await create_pool(
        dsn,
        app_name="wa_agent_tests",
        max_size=6,
        server_settings=server_settings,
        search_path=search_path(schema_name),
    )
    try:
        yield pool
    finally:
        await pool.close()


@pytest.fixture
async def db_pool(
    db: asyncpg.Connection, test_dsn: str, schema_name: str
) -> AsyncGenerator[asyncpg.Pool, None]:
    """An API-style pool (short lock and statement timeouts) on the migrated schema."""
    async for pool in _schema_pool(test_dsn, schema_name, API_SERVER_SETTINGS):
        yield pool


@pytest.fixture
async def worker_pool(
    db: asyncpg.Connection, test_dsn: str, schema_name: str
) -> AsyncGenerator[asyncpg.Pool, None]:
    """A worker-style pool (no lock timeout) on the migrated schema."""
    async for pool in _schema_pool(test_dsn, schema_name, WORKER_SERVER_SETTINGS):
        yield pool


@pytest.fixture
async def db_client(app: FastAPI, db_pool: asyncpg.Pool) -> AsyncGenerator[AsyncClient, None]:
    """HTTP client for the app, with its database pool on the throwaway schema."""
    app.state.pool = db_pool
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as c:
        yield c
