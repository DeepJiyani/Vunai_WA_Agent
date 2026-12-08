"""The asyncpg connection pool: one per process, created at startup."""

import json
from typing import TypeAlias

import asyncpg
from asyncpg.pool import PoolConnectionProxy

# A plain connection or one borrowed from the pool; both run the same queries.
Connection: TypeAlias = asyncpg.Connection | PoolConnectionProxy


async def _init_connection(conn: asyncpg.Connection) -> None:
    """Decode json and jsonb columns into Python objects, and back."""
    for type_name in ("json", "jsonb"):
        await conn.set_type_codec(
            type_name,
            encoder=lambda value: json.dumps(value, ensure_ascii=False),
            decoder=json.loads,
            schema="pg_catalog",
        )


async def create_pool(
    dsn: str,
    *,
    app_name: str,
    min_size: int = 1,
    max_size: int = 10,
) -> asyncpg.Pool:
    """Open a pool whose connections work in UTC and name their process.

    ``app_name`` shows in ``pg_stat_activity``, so it is clear which process
    (api, worker, tests) holds a connection.
    """
    pool = await asyncpg.create_pool(
        dsn,
        min_size=min_size,
        max_size=max_size,
        init=_init_connection,
        server_settings={"application_name": app_name, "timezone": "UTC"},
    )
    if pool is None:  # asyncpg types allow None; it never happens when awaited
        raise RuntimeError("asyncpg returned no pool")
    return pool
