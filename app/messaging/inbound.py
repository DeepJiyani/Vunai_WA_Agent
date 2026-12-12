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
from app.db.repos import approvals, conversations, events, messages, outbound, users
from app.messaging import commands
from app.messaging.parse import InboundMessage, StatusUpdate
from app.tasks import otp
from app.vault.service import Vault

logger = get_logger("messaging.inbound")

SaveOutcome = Literal["saved", "duplicate", "ignored"]
RESUMED = "resumed"  # in the event of the START that made a stopped user active again


@dataclass(frozen=True)
class SavedMessage:
    outcome: SaveOutcome
    user_id: int | None = None


async def save_message(
    pool: asyncpg.Pool, message: InboundMessage, vault: Vault | None = None
) -> SavedMessage:
    """Save one incoming message from an invited user and put it in their inbox.

    A message from anyone else (never invited, blocked, or stopped) is ignored:
    nothing is stored and nothing is ever sent, so chats that people handle by hand
    on the same WhatsApp number are left alone. One exception: the exact word START
    from a user who sent STOP makes them active again; the worker answers it with a
    fixed text.
    """
    async with pool.acquire() as conn, conn.transaction():
        user = await users.find(conn, wa_user_id=message.wa_user_id, phone=message.phone)
        if user is None:
            return SavedMessage("ignored")
        resumed = user.status == "stopped" and _is_start(message)
        if resumed:
            await users.set_status_by_id(conn, user.id, "active")
            logger.info("User %s sent START and is active again", user.id)
        elif user.status not in users.SERVED_STATUSES:
            return SavedMessage("ignored")

        await users.fill_identity(conn, user.id, wa_user_id=message.wa_user_id, phone=message.phone)
        if user.status == "invited":
            await users.activate_if_invited(conn, user.id)
            logger.info("User %s activated by their first message", user.id)

        text, details = message.text, message.details
        if message.type == "text" and otp.code_in(text) is not None:
            # A code a task waits for is never stored: only "[otp]" is (Phase 6).
            if await messages.exists(conn, message.wa_message_id):
                return SavedMessage("duplicate", user.id)
            taken = await otp.take_code(conn, user.id, text, vault)
            if taken is not None:
                text, details = otp.REDACTED, {**(details or {}), "otp": taken}
        message_id = await messages.insert_inbound(
            conn,
            user_id=user.id,
            wa_message_id=message.wa_message_id,
            type=message.type,
            text=text,
            reply_to_wa_id=message.reply_to_wa_id,
            payload=details,
            sent_at=message.sent_at,
        )
        if message_id is None:
            return SavedMessage("duplicate", user.id)

        await conversations.note_user_message(conn, user.id, message.sent_at)
        await events.insert(
            conn,
            user_id=user.id,
            kind="message",
            message_id=message_id,
            payload={RESUMED: True} if resumed else None,
        )
        return SavedMessage("saved", user.id)


def _is_start(message: InboundMessage) -> bool:
    return message.type == "text" and commands.detect(message.text or "") == "start"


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
        if new_status in ("delivered", "read"):  # an approval's 15 minutes start now
            outbound_id = await conn.fetchval(
                "SELECT id FROM outbound_messages WHERE wa_message_id = $1",
                status.wa_message_id,
            )
            if outbound_id is not None:
                await approvals.mark_delivered(conn, outbound_id)
    if new_status in ("failed", "held"):
        logger.warning(
            "Message %s was not delivered: status=%s code=%s",
            status.wa_message_id,
            new_status,
            status.error_code,
        )
    return new_status
