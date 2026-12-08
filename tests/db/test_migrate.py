"""Migration runner against real Postgres (D1 to D7)."""

import asyncio

import asyncpg
import pytest

from app.db.migrate import (
    Migration,
    MigrationError,
    assert_schema_current,
    checksum,
    load_migrations,
    pending_migrations,
    run_migrations,
)
from tests.db.conftest import connect


def make(version: int, name: str, sql: str) -> Migration:
    return Migration(version, name, sql, checksum(sql))


# Plain CREATE TABLE fails if run twice, so a double application cannot hide.
M1 = make(1, "first", "CREATE TABLE a (id int PRIMARY KEY);")
M2 = make(2, "second", "CREATE TABLE b (id int PRIMARY KEY); INSERT INTO b VALUES (1);")
M3 = make(3, "third", "CREATE TABLE c (id int PRIMARY KEY);")


async def applied_versions(conn: asyncpg.Connection) -> list[int]:
    return [
        r["version"] for r in await conn.fetch("SELECT version FROM schema_migrations ORDER BY 1")
    ]


async def table_exists(conn: asyncpg.Connection, name: str) -> bool:
    """Whether the test's own schema has the table (``public`` is on the path too)."""
    return bool(
        await conn.fetchval(
            "SELECT to_regclass(quote_ident(current_schema()) || '.' || $1) IS NOT NULL", name
        )
    )


async def test_empty_database_gets_every_migration(conn: asyncpg.Connection) -> None:
    applied = await run_migrations(conn, [M1, M2])
    assert [m.version for m in applied] == [1, 2]
    assert await applied_versions(conn) == [1, 2]
    assert await conn.fetchval("SELECT count(*) FROM b") == 1


async def test_second_run_applies_nothing(conn: asyncpg.Connection) -> None:
    await run_migrations(conn, [M1, M2])
    assert await run_migrations(conn, [M1, M2]) == []
    assert await applied_versions(conn) == [1, 2]


async def test_new_migration_is_applied_later(conn: asyncpg.Connection) -> None:
    await run_migrations(conn, [M1])
    applied = await run_migrations(conn, [M1, M2])
    assert [m.version for m in applied] == [2]


async def test_failing_migration_leaves_nothing_behind(conn: asyncpg.Connection) -> None:
    broken = make(2, "broken", "CREATE TABLE half (id int); SELECT * FROM no_such_table;")
    with pytest.raises(asyncpg.PostgresError):
        await run_migrations(conn, [M1, broken])
    assert await applied_versions(conn) == [1]
    assert await table_exists(conn, "a")
    assert not await table_exists(conn, "half")


async def test_edited_applied_migration_is_refused(conn: asyncpg.Connection) -> None:
    await run_migrations(conn, [M1])
    edited = make(1, "first", "CREATE TABLE a (id bigint PRIMARY KEY);")
    with pytest.raises(MigrationError, match="changed after it was applied"):
        await run_migrations(conn, [edited])


async def test_line_endings_do_not_count_as_an_edit(conn: asyncpg.Connection) -> None:
    lf_sql = "CREATE TABLE a (\n    id int PRIMARY KEY\n);\n"
    await run_migrations(conn, [make(1, "first", lf_sql)])
    same_file_with_crlf = make(1, "first", lf_sql.replace("\n", "\r\n"))
    assert await run_migrations(conn, [same_file_with_crlf]) == []


async def test_missing_file_for_applied_migration_is_refused(conn: asyncpg.Connection) -> None:
    await run_migrations(conn, [M1, M2])
    with pytest.raises(MigrationError, match="file is missing"):
        await run_migrations(conn, [M1])


async def test_pending_migration_below_latest_applied_is_refused(conn: asyncpg.Connection) -> None:
    await run_migrations(conn, [M1, M3])
    with pytest.raises(MigrationError, match="already applied"):
        await run_migrations(conn, [M1, M2, M3])
    assert not await table_exists(conn, "b")


async def test_concurrent_runners_apply_each_migration_once(
    conn: asyncpg.Connection, test_dsn: str, schema_name: str
) -> None:
    others = [await connect(test_dsn) for _ in range(3)]
    try:
        for other in others:
            await other.execute(f'SET search_path TO "{schema_name}"')
        results = await asyncio.gather(*(run_migrations(c, [M1, M2, M3]) for c in others))
    finally:
        for other in others:
            await other.close()
    assert sorted(len(r) for r in results) == [0, 0, 3]
    assert await applied_versions(conn) == [1, 2, 3]


async def test_assert_schema_current(conn: asyncpg.Connection) -> None:
    with pytest.raises(MigrationError, match="001_first"):
        await assert_schema_current(conn, [M1])
    assert [m.version for m in await pending_migrations(conn, [M1])] == [1]
    assert not await table_exists(conn, "schema_migrations")  # checking changes nothing

    await run_migrations(conn, [M1])
    await assert_schema_current(conn, [M1])
    with pytest.raises(MigrationError, match="002_second"):
        await assert_schema_current(conn, [M1, M2])


async def test_real_migrations_apply_cleanly(conn: asyncpg.Connection) -> None:
    real = load_migrations()
    assert [m.version for m in await run_migrations(conn, real)] == [m.version for m in real]
    assert await conn.fetchval("SELECT count(*) FROM pg_extension WHERE extname = 'vector'") == 1
    await assert_schema_current(conn, real)


async def test_a_history_table_later_on_the_search_path_is_not_used(
    conn: asyncpg.Connection, schema_name: str
) -> None:
    other = f"{schema_name}_other"
    await conn.execute(f'CREATE SCHEMA "{other}"')
    try:
        await conn.execute(f'SET search_path TO "{other}"')
        await run_migrations(conn, [M1])  # the other schema has its own history
        await conn.execute(f'SET search_path TO "{schema_name}", "{other}"')

        mine = make(1, "mine", "CREATE TABLE mine (id int PRIMARY KEY);")
        assert await pending_migrations(conn, [mine]) == [mine]
        await run_migrations(conn, [mine])
        assert await applied_versions(conn) == [1]
        assert await conn.fetchval("SELECT name FROM schema_migrations") == "mine"
    finally:
        await conn.execute(f'DROP SCHEMA "{other}" CASCADE')
