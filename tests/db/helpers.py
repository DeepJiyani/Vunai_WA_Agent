"""Small query helpers for database tests."""

from typing import Any

import asyncpg


async def row(conn: asyncpg.Connection, sql: str, *args: object) -> asyncpg.Record:
    """The first row of ``sql``; the test fails if there is none."""
    record = await conn.fetchrow(sql, *args)
    assert record is not None, f"no row for: {sql}"
    return record


async def value(conn: asyncpg.Connection, sql: str, *args: object) -> Any:
    """The first column of the first row of ``sql`` (None if there is no row)."""
    return await conn.fetchval(sql, *args)
