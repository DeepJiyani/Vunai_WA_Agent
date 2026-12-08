"""Save what Meta sends us: one short transaction per message or status.

Rule 2: the webhook never calls the model. For an invited user it saves the message
(a duplicate stops there), adds an event to their inbox, and the commit wakes the
worker. Messages from anyone else are ignored.

Locks are taken in one order everywhere: users, then conversations, then messages,
events and outbound messages. One transaction per item keeps each one short and
avoids lock cycles between webhook bodies.
"""

from dataclasses import dataclass
from typing import Literal

import asyncpg

from app.core.logging import get_logger
from app.db.repos import conversations, events, messages, outbound, users
from app.messaging.parse import InboundMessage, StatusUpdate

logger = get_logger("messaging.inbound")

SaveOutcome = Literal["saved", "duplicate", "ignored"]


@dataclass(frozen=True)
class SavedMessage:
    outcome: SaveOutcome
    user_id: int | None = None


async def save_message(pool: asyncpg.Pool, message: InboundMessage) -> SavedMessage:
    """Save one incoming message from an invited user and put it in their inbox.

    A message from anyone else (never invited, or blocked) is ignored: nothing is
    stored and nothing is ever sent, so chats that people handle by hand on the same
    WhatsApp number are left alone.
    """
    async with pool.acquire() as conn, conn.transaction():
        user = await users.find(conn, wa_user_id=message.wa_user_id, phone=message.phone)
        if user is None or user.status not in users.SERVED_STATUSES:
            return SavedMessage("ignored")

        await users.fill_identity(conn, user.id, wa_user_id=message.wa_user_id, phone=message.phone)
        if user.status == "invited":
            await users.activate_if_invited(conn, user.id)
            logger.info("User %s activated by their first message", user.id)

        message_id = await messages.insert_inbound(
            conn,
            user_id=user.id,
            wa_message_id=message.wa_message_id,
            type=message.type,
            text=message.text,
            reply_to_wa_id=message.reply_to_wa_id,
            payload=message.details,
            sent_at=message.sent_at,
        )
        if message_id is None:
            return SavedMessage("duplicate", user.id)

        await conversations.note_user_message(conn, user.id, message.sent_at)
        await events.insert(conn, user_id=user.id, kind="message", message_id=message_id)
        return SavedMessage("saved", user.id)


async def save_status(pool: asyncpg.Pool, status: StatusUpdate) -> str | None:
    """Apply one status update to the message we sent; returns the new status, if any."""
    ref = status.ref
    async with pool.acquire() as conn, conn.transaction():
        new_status = await outbound.apply_status(
            conn,
            wa_message_id=status.wa_message_id,
            status=status.status,
            ref=(ref.outbound_id, ref.attempt, ref.nonce) if ref else None,
            error_code=status.error_code,
            error=status.error,
        )
    if new_status in ("failed", "held"):
        logger.warning(
            "Message %s was not delivered: status=%s code=%s",
            status.wa_message_id,
            new_status,
            status.error_code,
        )
    return new_status
