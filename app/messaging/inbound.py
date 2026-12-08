"""Save what Meta sends us: one short transaction per message or status.

Rule 2: the webhook never calls the model. It saves the message (a duplicate stops
there), adds an event to the user's inbox, and the commit wakes the worker.

Locks are taken in one order everywhere: users, then conversations, then messages,
events and outbound messages. One transaction per item keeps each one short and
avoids lock cycles between webhook bodies.
"""

from dataclasses import dataclass
from typing import Literal

import asyncpg

from app.bot.language import detect_script
from app.core.logging import get_logger
from app.db.pool import Connection
from app.db.repos import conversations, events, messages, outbound, users
from app.messaging.parse import InboundMessage, StatusUpdate

logger = get_logger("messaging.inbound")

SaveOutcome = Literal["saved", "duplicate", "blocked"]


@dataclass(frozen=True)
class SavedMessage:
    outcome: SaveOutcome
    user_id: int
    status: users.UserStatus


async def save_message(pool: asyncpg.Pool, message: InboundMessage) -> SavedMessage:
    """Save one incoming message and put it in the user's inbox."""
    async with pool.acquire() as conn, conn.transaction():
        user = await _find_or_create_user(conn, message)
        status = user.status
        if status == "invited":
            status = await users.activate_if_invited(conn, user.id)
            logger.info("User %s activated by their first message", user.id)

        active = status == "active"
        message_id = await messages.insert_inbound(
            conn,
            user_id=user.id,
            wa_message_id=message.wa_message_id,
            type=message.type,
            # Nothing anyone wrote is kept unless they are an active user.
            text=message.text if active else None,
            reply_to_wa_id=message.reply_to_wa_id,
            payload=message.details if active else None,
            sent_at=message.sent_at,
        )
        if message_id is None:
            return SavedMessage("duplicate", user.id, status)
        if status == "blocked":
            return SavedMessage("blocked", user.id, status)

        await conversations.note_user_message(conn, user.id, message.sent_at)
        if active:
            await events.insert(conn, user_id=user.id, kind="message", message_id=message_id)
        else:
            script = detect_script(message.text or "").script
            await events.insert(
                conn,
                user_id=user.id,
                kind="unknown_contact",
                message_id=message_id,
                payload={"script": script},
            )
        return SavedMessage("saved", user.id, status)


async def _find_or_create_user(conn: Connection, message: InboundMessage) -> users.User:
    user = await users.find(conn, wa_user_id=message.wa_user_id, phone=message.phone)
    if user is not None:
        await users.fill_identity(conn, user.id, wa_user_id=message.wa_user_id, phone=message.phone)
        return user
    created = await users.create(
        conn,
        wa_user_id=message.wa_user_id,
        phone=message.phone,
        display_name=message.display_name,
    )
    if created is not None:
        return created
    # Another request created this user a moment ago; it has committed by now.
    found = await users.find(conn, wa_user_id=message.wa_user_id, phone=message.phone)
    if found is None:
        raise RuntimeError(f"User for message {message.wa_message_id} vanished while saving")
    return found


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
