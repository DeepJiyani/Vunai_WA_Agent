"""The asyncpg connection pool: one per process, created at startup."""

import json
from typing import TypeAlias

import asyncpg
from asyncpg.pool import PoolConnectionProxy

# A plain connection or one borrowed from the pool; both run the same queries.
Connection: TypeAlias = asyncpg.Connection | PoolConnectionProxy

# The API must answer Meta within a second: a busy row or a stuck database gives a
# quick error (and a 503, so Meta retries) rather than a hanging request.
API_SERVER_SETTINGS = {
    "lock_timeout": "500ms",
    "statement_timeout": "2s",
    "idle_in_transaction_session_timeout": "5s",
}
# What a lost or broken database connection raises. asyncpg reports a connection that
# died in the middle of a query as InternalClientError, which is none of the others.
DATABASE_ERRORS = (
    asyncpg.PostgresError,
    asyncpg.InterfaceError,
    asyncpg.InternalClientError,
    OSError,
    TimeoutError,
)

# The worker can wait longer, but a dead client must never hold row locks for long.
WORKER_SERVER_SETTINGS = {"idle_in_transaction_session_timeout": "30s"}


async def init_connection(conn: asyncpg.Connection) -> None:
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
    command_timeout: float | None = None,
    server_settings: dict[str, str] | None = None,
    search_path: str | None = None,
) -> asyncpg.Pool:
    """Open a pool whose connections work in UTC and name their process.

    ``app_name`` shows in ``pg_stat_activity``, so it is clear which process
    (api, worker, tests) holds a connection. ``search_path`` is for tests, which
    work in a throwaway schema.
    """
    settings = {"application_name": app_name, "timezone": "UTC", **(server_settings or {})}
    if search_path:
        settings["search_path"] = search_path
    pool = await asyncpg.create_pool(
        dsn,
        min_size=min_size,
        max_size=max_size,
        init=init_connection,
        command_timeout=command_timeout,
        max_inactive_connection_lifetime=60,
        server_settings=settings,
    )
    if pool is None:  # asyncpg types allow None; it never happens when awaited
        raise RuntimeError("asyncpg returned no pool")
    return pool
