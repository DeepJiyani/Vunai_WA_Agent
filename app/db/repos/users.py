"""The ``users`` table: who may talk to the bot, and how we recognise them.

A user is found by Meta's business-scoped user ID (BSUID) first, then by phone
number. The database creates the user's ``conversations`` row by trigger.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, cast

import asyncpg

from app.db.pool import Connection

# "unknown" is allowed by the table but no longer used: only invited numbers get a row.
# "stopped" is a user who sent STOP: ignored like a blocked one until they send START.
UserStatus = Literal["unknown", "invited", "active", "blocked", "stopped"]
Language = Literal["gu", "hi", "en"]

_COLUMNS = "id, phone, wa_user_id, status, display_name, language, timezone"

# Only these people are served. Everyone else is ignored completely.
SERVED_STATUSES = ("invited", "active")


@dataclass(frozen=True)
class User:
    id: int
    phone: str | None
    wa_user_id: str | None
    status: UserStatus
    display_name: str | None
    language: Language | None
    timezone: str


@dataclass(frozen=True)
class UserSummary:
    user: User
    created_at: datetime
    last_user_message_at: datetime | None


def _user(row: asyncpg.Record) -> User:
    return User(
        id=row["id"],
        phone=row["phone"],
        wa_user_id=row["wa_user_id"],
        status=cast(UserStatus, row["status"]),
        display_name=row["display_name"],
        language=cast(Language | None, row["language"]),
        timezone=row["timezone"],
    )


async def get(conn: Connection, user_id: int) -> User | None:
    row = await conn.fetchrow(f"SELECT {_COLUMNS} FROM users WHERE id = $1", user_id)
    return _user(row) if row else None


async def set_language(conn: Connection, user_id: int, language: Language) -> bool:
    """The language of the user's fixed texts, as they asked; False if no such user."""
    result = await conn.execute("UPDATE users SET language = $2 WHERE id = $1", user_id, language)
    return result == "UPDATE 1"


async def find(conn: Connection, *, wa_user_id: str | None, phone: str | None) -> User | None:
    """The user with this BSUID or phone number; a BSUID match wins."""
    row = await conn.fetchrow(
        f"""
        SELECT {_COLUMNS} FROM users
        WHERE wa_user_id = $1 OR phone = $2
        ORDER BY (wa_user_id = $1) IS TRUE DESC
        LIMIT 1
        """,
        wa_user_id,
        phone,
    )
    return _user(row) if row else None


async def fill_identity(
    conn: Connection, user_id: int, *, wa_user_id: str | None, phone: str | None
) -> None:
    """Fill a missing BSUID or phone number, never taking one another user owns."""
    await conn.execute(
        """
        UPDATE users u
        SET wa_user_id = CASE WHEN u.wa_user_id IS NULL AND $2::text IS NOT NULL
                               AND NOT EXISTS (SELECT 1 FROM users x WHERE x.wa_user_id = $2)
                              THEN $2 ELSE u.wa_user_id END,
            phone      = CASE WHEN u.phone IS NULL AND $3::text IS NOT NULL
                               AND NOT EXISTS (SELECT 1 FROM users x WHERE x.phone = $3)
                              THEN $3 ELSE u.phone END
        WHERE u.id = $1
          AND ((u.wa_user_id IS NULL AND $2::text IS NOT NULL)
               OR (u.phone IS NULL AND $3::text IS NOT NULL))
        """,
        user_id,
        wa_user_id,
        phone,
    )


async def activate_if_invited(conn: Connection, user_id: int) -> UserStatus:
    """An invited user becomes active with their first message; returns the status."""
    status = await conn.fetchval(
        """
        UPDATE users
        SET status = CASE WHEN status = 'invited' THEN 'active' ELSE status END,
            activated_at = CASE WHEN status = 'invited' THEN now() ELSE activated_at END
        WHERE id = $1
        RETURNING status
        """,
        user_id,
    )
    return cast(UserStatus, status)


async def invite(
    conn: Connection,
    *,
    phone: str,
    display_name: str | None = None,
    language: Language | None = None,
    force: bool = False,
) -> User:
    """Invite a phone number. An active user stays active; anyone else becomes invited.

    A user who sent STOP stays stopped, unless ``force``: their wish is not undone
    by accident.
    """
    row = await conn.fetchrow(
        f"""
        INSERT INTO users (phone, status, display_name, language)
        VALUES ($1, 'invited', $2, $3)
        ON CONFLICT (phone) DO UPDATE
        SET status = CASE WHEN users.status = 'active' THEN 'active'
                          WHEN users.status = 'stopped' AND NOT $4 THEN 'stopped'
                          ELSE 'invited' END,
            display_name = COALESCE(EXCLUDED.display_name, users.display_name),
            language = COALESCE(EXCLUDED.language, users.language)
        RETURNING {_COLUMNS}
        """,
        phone,
        display_name,
        language,
        force,
    )
    assert row is not None  # an upsert always returns its row
    return _user(row)


async def set_status(conn: Connection, *, phone: str, status: UserStatus) -> User | None:
    row = await conn.fetchrow(
        f"UPDATE users SET status = $2 WHERE phone = $1 RETURNING {_COLUMNS}", phone, status
    )
    return _user(row) if row else None


async def set_status_by_id(conn: Connection, user_id: int, status: UserStatus) -> None:
    await conn.execute("UPDATE users SET status = $2 WHERE id = $1", user_id, status)


async def delete(conn: Connection, user_id: int) -> None:
    """Delete the user's row. Every table that holds their data is deleted with it."""
    await conn.execute("DELETE FROM users WHERE id = $1", user_id)


async def list_all(conn: Connection) -> list[UserSummary]:
    rows = await conn.fetch(
        f"""
        SELECT {", ".join("u." + c for c in _COLUMNS.split(", "))},
               u.created_at, c.last_user_message_at
        FROM users u JOIN conversations c ON c.user_id = u.id
        ORDER BY u.id
        """
    )
    return [UserSummary(_user(r), r["created_at"], r["last_user_message_at"]) for r in rows]
