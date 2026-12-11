"""The ``messages`` table: the chat history (the user's messages and our replies)."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, cast

import asyncpg

from app.db.pool import Connection

Role = Literal["user", "assistant"]
# More rows than any token budget holds; the context builder picks from them.
HISTORY_ROWS = 400
SESSION_ROWS = 2_000  # the most one session close reads
COMMAND_TYPE = "command"  # a message that code handled as a command (STOP, YES, ...)
_HISTORY_COLUMNS = "m.id, m.role, m.type, m.text, m.reply_to_wa_id, m.sent_at, m.created_at"
# Our replies that never reached the user (failed, held, unknown, or not sent yet)
# are not part of the conversation: the model must not think it said them.
_REACHED_THE_USER = """(m.role = 'user' OR EXISTS (
    SELECT 1 FROM outbound_messages o
    WHERE o.message_id = m.id AND o.status IN ('sent', 'delivered', 'read')))"""


@dataclass(frozen=True)
class HistoryMessage:
    id: int
    role: Role
    type: str
    text: str | None
    reply_to_wa_id: str | None
    sent_at: datetime | None
    created_at: datetime


async def insert_inbound(
    conn: Connection,
    *,
    user_id: int,
    wa_message_id: str,
    type: str,
    text: str | None,
    reply_to_wa_id: str | None,
    payload: dict[str, Any] | None,
    sent_at: datetime,
) -> int | None:
    """Save a user's message; None if this WhatsApp message was saved before."""
    return await conn.fetchval(
        """
        INSERT INTO messages
            (user_id, role, wa_message_id, type, text, reply_to_wa_id, payload, sent_at)
        VALUES ($1, 'user', $2, $3, $4, $5, $6, $7)
        ON CONFLICT (wa_message_id) DO NOTHING
        RETURNING id
        """,
        user_id,
        wa_message_id,
        type,
        text,
        reply_to_wa_id,
        payload,
        sent_at,
    )


async def exists(conn: Connection, wa_message_id: str) -> bool:
    """Whether this WhatsApp message was saved before."""
    found = await conn.fetchval("SELECT 1 FROM messages WHERE wa_message_id = $1", wa_message_id)
    return found is not None


async def insert_reply(
    conn: Connection,
    *,
    user_id: int,
    text: str,
    session_id: int | None = None,
    from_outside: bool = False,
) -> int:
    """Save one of our replies in the history, in the session of what it answers;
    ``from_outside``: the run that wrote it read outside content (Phase 5)."""
    message_id = await conn.fetchval(
        "INSERT INTO messages (user_id, role, type, text, session_id, from_outside) "
        "VALUES ($1, 'assistant', 'text', $2, $3, $4) RETURNING id",
        user_id,
        text,
        session_id,
        from_outside,
    )
    return cast(int, message_id)


async def open_history(
    conn: Connection,
    user_id: int,
    *,
    up_to_id: int | None = None,
    session_id: int | None = None,
    limit: int = HISTORY_ROWS,
) -> list[HistoryMessage]:
    """The messages that are not summarised yet, oldest first: those of the user's
    open sessions, after the point up to which a session was folded. With
    ``session_id``, only that session's.

    At most the latest ``limit``, and none of the user's after ``up_to_id``: a turn
    passes its newest message, because what the user wrote after the turn began
    belongs to the next turn.

    Our replies that never reached the user are left out.
    """
    rows = await conn.fetch(
        f"""
        SELECT * FROM (
            SELECT {_HISTORY_COLUMNS}
            FROM messages m
            JOIN sessions s ON s.id = m.session_id
            WHERE m.user_id = $1
              AND s.closed_at IS NULL
              AND (s.folded_through_id IS NULL OR m.id > s.folded_through_id)
              AND ($3::bigint IS NULL OR m.id <= $3 OR m.role = 'assistant')
              AND ($4::bigint IS NULL OR m.session_id = $4)
              AND {_REACHED_THE_USER}
            ORDER BY m.id DESC
            LIMIT $2
        ) recent
        ORDER BY id
        """,
        user_id,
        limit,
        up_to_id,
        session_id,
    )
    return [_history_message(r) for r in rows]


async def of_session(
    conn: Connection, session_id: int, *, limit: int = SESSION_ROWS
) -> list[HistoryMessage]:
    """All messages of one session, folded or not, oldest first (the latest ``limit``).

    Our replies that never reached the user are left out.
    """
    rows = await conn.fetch(
        f"""
        SELECT * FROM (
            SELECT {_HISTORY_COLUMNS}
            FROM messages m
            WHERE m.session_id = $1 AND {_REACHED_THE_USER}
            ORDER BY m.id DESC
            LIMIT $2
        ) latest
        ORDER BY id
        """,
        session_id,
        limit,
    )
    return [_history_message(r) for r in rows]


def _history_message(row: asyncpg.Record) -> HistoryMessage:
    return HistoryMessage(
        id=row["id"],
        role=cast(Role, row["role"]),
        type=row["type"],
        text=row["text"],
        reply_to_wa_id=row["reply_to_wa_id"],
        sent_at=row["sent_at"],
        created_at=row["created_at"],
    )


@dataclass(frozen=True)
class Inbound:
    """A user's message as a turn needs it."""

    id: int
    wa_message_id: str
    type: str
    text: str | None
    reply_to_wa_id: str | None
    sent_at: datetime
    payload: dict[str, Any] | None = None  # e.g. the ID of a pressed button


async def by_ids(conn: Connection, message_ids: list[int]) -> list[Inbound]:
    """The user's messages with these IDs, oldest first."""
    rows = await conn.fetch(
        """
        SELECT id, wa_message_id, type, text, reply_to_wa_id, sent_at, payload
        FROM messages
        WHERE id = ANY($1::bigint[]) AND role = 'user'
        ORDER BY id
        """,
        message_ids,
    )
    return [Inbound(**dict(r)) for r in rows]


async def quoted_text(conn: Connection, user_id: int, wa_message_id: str) -> str | None:
    """The text of a message the user quoted: one of theirs, or one of our replies."""
    return await conn.fetchval(
        """
        SELECT text FROM messages WHERE user_id = $1 AND wa_message_id = $2
        UNION ALL
        SELECT body FROM outbound_messages WHERE user_id = $1 AND wa_message_id = $2
        LIMIT 1
        """,
        user_id,
        wa_message_id,
    )


@dataclass(frozen=True)
class Unassigned:
    """A message that has no session yet."""

    id: int
    role: Role
    sent_at: datetime  # Meta's send time; for our replies, when the row was made


async def without_session(conn: Connection, user_id: int) -> list[Unassigned]:
    """The user's messages that have no session yet, oldest first."""
    rows = await conn.fetch(
        """
        SELECT id, role, COALESCE(sent_at, created_at) AS sent_at
        FROM messages
        WHERE user_id = $1 AND session_id IS NULL
        ORDER BY id
        """,
        user_id,
    )
    return [Unassigned(r["id"], cast(Role, r["role"]), r["sent_at"]) for r in rows]


async def set_session(conn: Connection, message_ids: list[int], session_id: int) -> None:
    await conn.execute(
        "UPDATE messages SET session_id = $2 WHERE id = ANY($1::bigint[])", message_ids, session_id
    )


async def user_texts(conn: Connection, session_id: int) -> list[str]:
    """What the user typed in this session, oldest first, without commands."""
    rows = await conn.fetch(
        """
        SELECT text FROM messages
        WHERE session_id = $1 AND role = 'user' AND text IS NOT NULL AND type <> $2
        ORDER BY id
        """,
        session_id,
        COMMAND_TYPE,
    )
    return [r["text"] for r in rows]


async def mark_as_commands(conn: Connection, message_ids: list[int]) -> None:
    """These messages were commands (STOP, YES, ...): they are no part of the chat."""
    await conn.execute(
        "UPDATE messages SET type = $2 WHERE id = ANY($1::bigint[]) AND role = 'user'",
        message_ids,
        COMMAND_TYPE,
    )


async def delete_older_than(conn: Connection, *, days: int) -> int:
    """Retention: delete the messages older than this, with their inbox entries and
    send records (the tables delete those with the message).

    A message stays while its session is not closed, so nothing goes before its
    summary and facts exist, and while its inbox entry is not handled. Returns how
    many messages were deleted.
    """
    result = await conn.execute(
        """
        DELETE FROM messages m
        WHERE m.created_at < now() - make_interval(days => $1)
          AND NOT EXISTS (
              SELECT 1 FROM sessions s WHERE s.id = m.session_id AND s.closed_at IS NULL)
          AND NOT EXISTS (
              SELECT 1 FROM events e WHERE e.message_id = m.id AND e.processed_at IS NULL)
        """,
        days,
    )
    return int(result.split()[-1])
