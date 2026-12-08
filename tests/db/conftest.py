"""Fixtures for tests that need the real Postgres test database.

These tests never skip: if Postgres is not running they fail with a hint.
Each test gets its own throwaway schema, dropped afterwards.
"""

import uuid
from collections.abc import AsyncGenerator
from urllib.parse import urlparse

import asyncpg
import pytest

from app.core.config import Settings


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
        return await asyncpg.connect(dsn, timeout=10)
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.fail(f"Cannot reach the test database ({exc}). Run: docker compose up -d --wait")


@pytest.fixture
def schema_name() -> str:
    return f"t_{uuid.uuid4().hex[:12]}"


@pytest.fixture
async def conn(test_dsn: str, schema_name: str) -> AsyncGenerator[asyncpg.Connection, None]:
    """A connection whose search_path is a fresh, empty schema."""
    connection = await connect(test_dsn)
    await connection.execute(f'CREATE SCHEMA "{schema_name}"')
    await connection.execute(f'SET search_path TO "{schema_name}"')
    try:
        yield connection
    finally:
        await connection.execute(f'DROP SCHEMA "{schema_name}" CASCADE')
        await connection.close()
