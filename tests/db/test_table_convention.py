"""The table convention (D8, D9): deleting a user deletes all their rows."""

import asyncpg

from app.db.migrate import load_migrations, run_migrations
from tests.db.table_convention import ALLOWED_WITHOUT_USER, tables_not_deleted_with_user

USERS = "CREATE TABLE users (id bigint PRIMARY KEY);"


async def failing(conn: asyncpg.Connection, schema: str, ddl: str) -> list[str]:
    await conn.execute(ddl)
    return await tables_not_deleted_with_user(conn, schema)


async def test_direct_cascade_passes(conn: asyncpg.Connection, schema_name: str) -> None:
    ddl = USERS + "CREATE TABLE notes (user_id bigint REFERENCES users ON DELETE CASCADE);"
    assert await failing(conn, schema_name, ddl) == []


async def test_cascade_chain_passes(conn: asyncpg.Connection, schema_name: str) -> None:
    ddl = USERS + (
        "CREATE TABLE tasks (id bigint PRIMARY KEY,"
        " user_id bigint REFERENCES users ON DELETE CASCADE);"
        "CREATE TABLE task_steps (task_id bigint REFERENCES tasks ON DELETE CASCADE);"
    )
    assert await failing(conn, schema_name, ddl) == []


async def test_foreign_key_without_cascade_fails(
    conn: asyncpg.Connection, schema_name: str
) -> None:
    ddl = USERS + "CREATE TABLE notes (user_id bigint REFERENCES users);"
    assert await failing(conn, schema_name, ddl) == ["notes"]


async def test_chain_broken_in_the_middle_fails(conn: asyncpg.Connection, schema_name: str) -> None:
    ddl = USERS + (
        "CREATE TABLE tasks (id bigint PRIMARY KEY, user_id bigint REFERENCES users);"
        "CREATE TABLE task_steps (task_id bigint REFERENCES tasks ON DELETE CASCADE);"
    )
    assert await failing(conn, schema_name, ddl) == ["task_steps", "tasks"]


async def test_table_without_foreign_key_fails(conn: asyncpg.Connection, schema_name: str) -> None:
    assert await failing(conn, schema_name, USERS + "CREATE TABLE loose (x int);") == ["loose"]


async def test_allowed_table_passes(conn: asyncpg.Connection, schema_name: str) -> None:
    await conn.execute("CREATE TABLE settings_cache (x int);")
    allowed = {"settings_cache": "test"}
    assert await tables_not_deleted_with_user(conn, schema_name, allowed) == []


async def test_allow_list_entries_have_reasons() -> None:
    assert all(reason.strip() for reason in ALLOWED_WITHOUT_USER.values())


async def test_real_schema_follows_the_convention(
    conn: asyncpg.Connection, schema_name: str
) -> None:
    await run_migrations(conn, load_migrations())
    assert await tables_not_deleted_with_user(conn, schema_name) == []
