"""The ``sessions`` table: stretches of conversation, and what is kept of them.

A session is open until its summary and facts are saved (``closed_at``). Only the
worker that holds the user's lock writes here, inside a fenced transaction.
"""

from dataclasses import dataclass
from datetime import datetime

import asyncpg

from app.db.pool import Connection

_COLUMNS = (
    "id, user_id, started_at, last_message_at, close_after, closed_at, close_attempts, "
    "close_error, summary, rolling_summary, folded_through_id, fold_failures"
)


@dataclass(frozen=True)
class Session:
    id: int
    user_id: int
    started_at: datetime  # Meta time of its first message
    last_message_at: datetime  # Meta time of the user's latest message in it
    close_after: datetime  # when the close is due
    closed_at: datetime | None
    close_attempts: int
    close_error: str | None  # why it was closed without a summary
    summary: str | None
    rolling_summary: str | None  # the older turns of a long session
    folded_through_id: int | None  # messages up to this ID are in rolling_summary
    fold_failures: int


def _session(row: asyncpg.Record) -> Session:
    return Session(**dict(row))


async def create(
    conn: Connection, *, user_id: int, started_at: datetime, close_after: datetime
) -> Session:
    row = await conn.fetchrow(
        f"""
        INSERT INTO sessions (user_id, started_at, last_message_at, close_after)
        VALUES ($1, $2, $2, $3)
        RETURNING {_COLUMNS}
        """,
        user_id,
        started_at,
        close_after,
    )
    assert row is not None  # an insert always returns its row
    return _session(row)


async def get(conn: Connection, session_id: int) -> Session | None:
    row = await conn.fetchrow(f"SELECT {_COLUMNS} FROM sessions WHERE id = $1", session_id)
    return _session(row) if row else None


async def newest(conn: Connection, user_id: int) -> Session | None:
    """The user's latest session, closed or not."""
    row = await conn.fetchrow(
        f"SELECT {_COLUMNS} FROM sessions WHERE user_id = $1 ORDER BY id DESC LIMIT 1", user_id
    )
    return _session(row) if row else None


async def latest_summarised(conn: Connection, user_id: int) -> Session | None:
    """The user's last closed session that has a summary."""
    row = await conn.fetchrow(
        f"""
        SELECT {_COLUMNS} FROM sessions
        WHERE user_id = $1 AND closed_at IS NOT NULL AND summary IS NOT NULL
        ORDER BY id DESC
        LIMIT 1
        """,
        user_id,
    )
    return _session(row) if row else None


async def extend(
    conn: Connection, session_id: int, *, last_message_at: datetime, close_after: datetime
) -> None:
    """A later message joined the session: its close moves with it. Times never go back."""
    await conn.execute(
        """
        UPDATE sessions
        SET last_message_at = GREATEST(last_message_at, $2),
            close_after = GREATEST(close_after, $3)
        WHERE id = $1
        """,
        session_id,
        last_message_at,
        close_after,
    )


async def next_due(conn: Connection, user_id: int) -> Session | None:
    """The user's oldest open session whose close is due (database time)."""
    row = await conn.fetchrow(
        f"""
        SELECT {_COLUMNS} FROM sessions
        WHERE user_id = $1 AND closed_at IS NULL AND close_after <= now()
        ORDER BY id
        LIMIT 1
        """,
        user_id,
    )
    return _session(row) if row else None


async def close(
    conn: Connection, session_id: int, *, summary: str | None, error: str | None = None
) -> bool:
    """Close the session with its summary, or without one and the reason why.

    False if it was closed before: a second close changes nothing.
    """
    closed = await conn.fetchval(
        """
        UPDATE sessions
        SET closed_at = now(), summary = $2, close_error = $3
        WHERE id = $1 AND closed_at IS NULL
        RETURNING id
        """,
        session_id,
        summary,
        error,
    )
    return closed is not None


async def postpone_close(
    conn: Connection, session_id: int, *, close_after: datetime, failed: bool
) -> int:
    """Try the close again at ``close_after``; returns the failed attempts so far.

    ``failed`` is False when the wait is nobody's fault (the day's calls are used up).
    """
    attempts = await conn.fetchval(
        """
        UPDATE sessions
        SET close_after = $2, close_attempts = close_attempts + $3
        WHERE id = $1 AND closed_at IS NULL
        RETURNING close_attempts
        """,
        session_id,
        close_after,
        1 if failed else 0,
    )
    return attempts or 0


async def save_fold(
    conn: Connection, session_id: int, *, rolling_summary: str, folded_through_id: int
) -> None:
    """The session's older turns are now in ``rolling_summary``, up to this message."""
    await conn.execute(
        """
        UPDATE sessions
        SET rolling_summary = $2, folded_through_id = $3, fold_failures = 0
        WHERE id = $1
        """,
        session_id,
        rolling_summary,
        folded_through_id,
    )


async def count_fold_failure(conn: Connection, session_id: int) -> int:
    """Returns the fold failures in a row so far."""
    failures = await conn.fetchval(
        "UPDATE sessions SET fold_failures = fold_failures + 1 WHERE id = $1 "
        "RETURNING fold_failures",
        session_id,
    )
    return failures or 0
