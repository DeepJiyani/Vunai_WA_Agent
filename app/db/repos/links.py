"""The ``one_time_links`` table: links the bot sent, kept only as hashes.

A link is used by one atomic update (the button on its page): unknown, used or expired
links change nothing. A Google link also keeps the hash of its OAuth state, which the
callback uses once.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from app.db.pool import Connection

Purpose = Literal["google", "login"]

_COLUMNS = "id, user_id, purpose, language, expires_at, used_at"


@dataclass(frozen=True)
class Link:
    id: int
    user_id: int
    purpose: Purpose
    language: str
    expires_at: datetime
    used_at: datetime | None


def _link(row) -> Link:
    return Link(**dict(row))


async def add(
    conn: Connection,
    *,
    user_id: int,
    purpose: Purpose,
    token_hash: bytes,
    language: str,
    minutes: int,
) -> Link:
    row = await conn.fetchrow(
        f"""
        INSERT INTO one_time_links (user_id, purpose, token_hash, language, expires_at)
        VALUES ($1, $2, $3, $4, now() + make_interval(mins => $5))
        RETURNING {_COLUMNS}
        """,
        user_id,
        purpose,
        token_hash,
        language,
        minutes,
    )
    return _link(row)


async def find_open(conn: Connection, token_hash: bytes) -> Link | None:
    """A link that can still be used. Reading it changes nothing (a link preview)."""
    row = await conn.fetchrow(
        f"""
        SELECT {_COLUMNS} FROM one_time_links
        WHERE token_hash = $1 AND used_at IS NULL AND expires_at > now()
        """,
        token_hash,
    )
    return None if row is None else _link(row)


async def use(
    conn: Connection, token_hash: bytes, *, state_hash: bytes | None = None
) -> Link | None:
    """Use a link once. None: unknown, used, or expired."""
    row = await conn.fetchrow(
        f"""
        UPDATE one_time_links SET used_at = now(), oauth_state_hash = $2
        WHERE token_hash = $1 AND used_at IS NULL AND expires_at > now()
        RETURNING {_COLUMNS}
        """,
        token_hash,
        state_hash,
    )
    return None if row is None else _link(row)


async def take_state(conn: Connection, state_hash: bytes, *, minutes: int) -> Link | None:
    """The Google link whose button gave this OAuth state, once, within ``minutes``."""
    row = await conn.fetchrow(
        f"""
        UPDATE one_time_links SET oauth_state_hash = NULL
        WHERE oauth_state_hash = $1 AND purpose = 'google'
          AND used_at > now() - make_interval(mins => $2)
        RETURNING {_COLUMNS}
        """,
        state_hash,
        minutes,
    )
    return None if row is None else _link(row)


async def made_today(conn: Connection, user_id: int) -> int:
    count = await conn.fetchval(
        "SELECT count(*) FROM one_time_links "
        "WHERE user_id = $1 AND created_at > now() - interval '1 day'",
        user_id,
    )
    return int(count or 0)
