"""Which session a message belongs to.

A message that comes more than the gap (45 minutes) after the user's previous one
starts a new session. The times compared are Meta's send times, so the rule needs no
clock. The worker gives messages their session under the user's lock, so every write
to ``sessions`` is made by the lock's holder.
"""

import dataclasses
from datetime import datetime, timedelta

from app.db.pool import Connection
from app.db.repos import messages, sessions
from app.db.repos.sessions import Session


def starts_new_session(sent_at: datetime, last_message_at: datetime | None, gap: timedelta) -> bool:
    """Whether a user message sent at ``sent_at`` starts a new session.

    A message that Meta delivered late (sent before the latest one) stays in the session.
    """
    return last_message_at is None or sent_at - last_message_at > gap


async def attach_messages(conn: Connection, user_id: int, *, gap: timedelta) -> Session | None:
    """Give every message of the user that has no session its session.

    A user message joins the newest session if that one is open and the gap is not
    longer than ``gap``; otherwise it starts a new one. A reply joins the session of
    the messages before it. Call it inside a fenced transaction.

    Returns the user's newest session; None for a user without messages.
    """
    current = await sessions.newest(conn, user_id)
    joined: dict[int, list[int]] = {}
    for message in await messages.without_session(conn, user_id):
        if message.role == "user":
            current = await _session_for(conn, user_id, current, message.sent_at, gap)
        if current is not None:
            joined.setdefault(current.id, []).append(message.id)
    for session_id, message_ids in joined.items():
        await messages.set_session(conn, message_ids, session_id)
    return current


async def _session_for(
    conn: Connection, user_id: int, current: Session | None, sent_at: datetime, gap: timedelta
) -> Session:
    """The session a user message sent at ``sent_at`` belongs to: ``current`` or a new one."""
    if (
        current is None
        or current.closed_at is not None
        or starts_new_session(sent_at, current.last_message_at, gap)
    ):
        return await sessions.create(
            conn, user_id=user_id, started_at=sent_at, close_after=sent_at + gap
        )
    if sent_at <= current.last_message_at:
        return current
    await sessions.extend(conn, current.id, last_message_at=sent_at, close_after=sent_at + gap)
    return dataclasses.replace(current, last_message_at=sent_at, close_after=sent_at + gap)
