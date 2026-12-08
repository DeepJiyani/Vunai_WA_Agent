"""The ``messages`` table: the chat history (the user's messages and our replies)."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, cast

from app.db.pool import Connection

Role = Literal["user", "assistant"]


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


async def insert_reply(conn: Connection, *, user_id: int, text: str) -> int:
    """Save one of our replies in the history."""
    message_id = await conn.fetchval(
        "INSERT INTO messages (user_id, role, type, text) "
        "VALUES ($1, 'assistant', 'text', $2) RETURNING id",
        user_id,
        text,
    )
    return cast(int, message_id)


async def recent_history(
    conn: Connection, user_id: int, *, limit: int, up_to_id: int | None = None
) -> list[HistoryMessage]:
    """The latest ``limit`` messages, oldest first; none of the user's after ``up_to_id``.

    A turn passes its newest message as ``up_to_id``: what the user wrote after the
    turn began belongs to the next turn.

    Our replies that never reached the user (failed, held, unknown, or not sent yet)
    are left out, so the model does not think it said them.
    """
    rows = await conn.fetch(
        """
        SELECT * FROM (
            SELECT m.id, m.role, m.type, m.text, m.reply_to_wa_id, m.sent_at, m.created_at
            FROM messages m
            WHERE m.user_id = $1
              AND ($3::bigint IS NULL OR m.id <= $3 OR m.role = 'assistant')
              AND (m.role = 'user' OR EXISTS (
                    SELECT 1 FROM outbound_messages o
                    WHERE o.message_id = m.id AND o.status IN ('sent', 'delivered', 'read')))
            ORDER BY m.id DESC
            LIMIT $2
        ) recent
        ORDER BY id
        """,
        user_id,
        limit,
        up_to_id,
    )
    return [
        HistoryMessage(
            id=r["id"],
            role=cast(Role, r["role"]),
            type=r["type"],
            text=r["text"],
            reply_to_wa_id=r["reply_to_wa_id"],
            sent_at=r["sent_at"],
            created_at=r["created_at"],
        )
        for r in rows
    ]


@dataclass(frozen=True)
class Inbound:
    """A user's message as a turn needs it."""

    id: int
    wa_message_id: str
    type: str
    text: str | None
    reply_to_wa_id: str | None
    sent_at: datetime


async def by_ids(conn: Connection, message_ids: list[int]) -> list[Inbound]:
    """The user's messages with these IDs, oldest first."""
    rows = await conn.fetch(
        """
        SELECT id, wa_message_id, type, text, reply_to_wa_id, sent_at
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
