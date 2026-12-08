"""The ``conversations`` table: one row per user, holding the user's lock.

The lock is a lease (``lock_expires_at``) plus a fencing token (``lock_token``),
raised on every claim. Only database time is used. Every write a worker makes for a
user starts with :func:`fence`, which fails once the worker's token is stale.
"""

from dataclasses import dataclass
from datetime import datetime

from app.db.pool import Connection


@dataclass(frozen=True)
class Claim:
    user_id: int
    token: int


@dataclass(frozen=True)
class Fenced:
    """What a fenced transaction may need to know about the conversation."""

    last_user_message_at: datetime | None
    last_notice_at: datetime | None


async def note_user_message(conn: Connection, user_id: int, sent_at: datetime) -> None:
    """Remember the time of the user's latest message (the 24-hour window)."""
    await conn.execute(
        """
        UPDATE conversations
        SET last_user_message_at = GREATEST(last_user_message_at, $2), updated_at = now()
        WHERE user_id = $1
        """,
        user_id,
        sent_at,
    )
