"""Small query helpers for database tests."""

from typing import Any

import asyncpg

from app.db.repos import users
from app.db.repos.conversations import Claim


async def row(conn: asyncpg.Connection, sql: str, *args: object) -> asyncpg.Record:
    """The first row of ``sql``; the test fails if there is none."""
    record = await conn.fetchrow(sql, *args)
    assert record is not None, f"no row for: {sql}"
    return record


async def value(conn: asyncpg.Connection, sql: str, *args: object) -> Any:
    """The first column of the first row of ``sql`` (None if there is no row)."""
    return await conn.fetchval(sql, *args)


async def add_bsuid_user(conn: asyncpg.Connection, wa_user_id: str, status: str = "invited") -> int:
    """A user known only by their Meta user ID (the invite script works by phone)."""
    return await value(
        conn,
        "INSERT INTO users (wa_user_id, status) VALUES ($1, $2) RETURNING id",
        wa_user_id,
        status,
    )


async def active_user(conn: asyncpg.Connection, phone: str = "919800000001") -> users.User:
    """An active user whose last message was just now (the 24-hour window is open)."""
    user = await users.invite(conn, phone=phone)
    await users.activate_if_invited(conn, user.id)
    await conn.execute(
        "UPDATE conversations SET last_user_message_at = now() WHERE user_id = $1", user.id
    )
    return user


async def take_lock(conn: asyncpg.Connection, user_id: int, lease_seconds: int = 60) -> Claim:
    """Claim a user as a worker would, whatever work they have; older claims go stale."""
    token = await value(
        conn,
        "UPDATE conversations SET lock_token = lock_token + 1, lock_owner = 'test:1', "
        "lock_expires_at = now() + make_interval(secs => $2) WHERE user_id = $1 "
        "RETURNING lock_token",
        user_id,
        lease_seconds,
    )
    return Claim(user_id, token, lease_seconds)
