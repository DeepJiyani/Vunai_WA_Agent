"""The ``events`` table: each user's inbox.

Everything that concerns a user lands here. The worker holding the user's lock
handles the events and marks exactly those it loaded (by ID) as processed.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.db.pool import Connection

INBOX_CHANNEL = "wa_inbox"


@dataclass(frozen=True)
class Event:
    id: int
    kind: str
    message_id: int | None
    payload: dict[str, Any] | None
    attempts: int
    created_at: datetime


async def insert(
    conn: Connection,
    *,
    user_id: int,
    kind: str,
    message_id: int | None = None,
    payload: dict[str, Any] | None = None,
    dedupe_key: str | None = None,
) -> int | None:
    """Add an event and wake the worker when the transaction commits.

    Returns None if an event with the same ``dedupe_key`` exists.
    """
    event_id = await conn.fetchval(
        """
        INSERT INTO events (user_id, kind, message_id, payload, dedupe_key)
        VALUES ($1, $2, $3, $4, $5)
        ON CONFLICT (dedupe_key) DO NOTHING
        RETURNING id
        """,
        user_id,
        kind,
        message_id,
        payload,
        dedupe_key,
    )
    if event_id is not None:
        await conn.execute("SELECT pg_notify($1, $2)", INBOX_CHANNEL, str(user_id))
    return event_id


async def pending(conn: Connection, user_id: int, *, limit: int) -> list[Event]:
    """The user's unprocessed events, oldest first."""
    rows = await conn.fetch(
        """
        SELECT id, kind, message_id, payload, attempts, created_at
        FROM events
        WHERE user_id = $1 AND processed_at IS NULL
        ORDER BY id
        LIMIT $2
        """,
        user_id,
        limit,
    )
    return [
        Event(r["id"], r["kind"], r["message_id"], r["payload"], r["attempts"], r["created_at"])
        for r in rows
    ]


async def count_attempt(conn: Connection, event_ids: list[int]) -> None:
    """Record that a turn started on these events (a bad event cannot loop forever)."""
    await conn.execute(
        "UPDATE events SET attempts = attempts + 1 WHERE id = ANY($1::bigint[])", event_ids
    )


async def mark_processed(
    conn: Connection, user_id: int, event_ids: list[int], *, error: str | None = None
) -> int:
    """Mark exactly these events processed; returns how many were still open."""
    result = await conn.execute(
        """
        UPDATE events SET processed_at = now(), last_error = COALESCE($3, last_error)
        WHERE user_id = $1 AND id = ANY($2::bigint[]) AND processed_at IS NULL
        """,
        user_id,
        event_ids,
        error,
    )
    return int(result.split()[-1])


async def delete_handled_older_than(conn: Connection, *, days: int) -> int:
    """Retention: delete handled inbox entries older than this that belong to no
    message (an entry of a message is deleted together with its message)."""
    result = await conn.execute(
        """
        DELETE FROM events
        WHERE message_id IS NULL AND processed_at IS NOT NULL
          AND created_at < now() - make_interval(days => $1)
        """,
        days,
    )
    return int(result.split()[-1])
