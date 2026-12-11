"""The turn for a privacy command: a fixed text, no model call.

STOP works at once: the user is ignored from then on, until they send START.
"Delete my data" asks for a YES within ten minutes. On YES a last text is saved
together with a ``delete_user`` event; the text is sent first, then the event is
handled: the user's row goes, and everything stored about them goes with it.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.core.logging import get_logger
from app.db.repos import conversations, events, messages, outbound, tasks, users
from app.db.repos.conversations import Claim
from app.db.repos.events import Event
from app.db.repos.messages import Inbound
from app.db.repos.users import User
from app.messaging import commands, fallbacks, privacy
from app.messaging.fallbacks import FallbackKey
from app.messaging.inbound import RESUMED
from app.messaging.outbound import Outbox
from app.tasks import ops as task_ops
from app.tasks import texts as task_texts

if TYPE_CHECKING:
    from app.worker.turn import TurnDeps

logger = get_logger("worker.command")

DELETE_EVENT = "delete_user"
DELETE_COMMAND = "delete"  # the pending command that waits for a YES
CONFIRM_MINUTES = 10


@dataclass(frozen=True)
class NotACommand:
    """The messages are ordinary chat."""

    note: str | None = None  # for the model, when a request to delete was not confirmed


def wants_deletion(batch: list[Event]) -> bool:
    return any(event.kind == DELETE_EVENT for event in batch)


async def run_command(
    deps: "TurnDeps",
    claim: Claim,
    user: User,
    outbox: Outbox,
    batch: list[Event],
    chat: list[Inbound],
) -> float | NotACommand:
    """Answer the messages with a fixed text if they are a command.

    Returns the seconds to leave the user alone, or ``NotACommand``.

    Raises:
        LockLost: another worker took over; nothing was left half-done.
    """
    found = [commands.detect(m.text) if m.type == "text" and m.text else None for m in chat]
    resumed = any((event.payload or {}).get(RESUMED) for event in batch)
    typed = "\n".join(m.text for m in chat if m.text)
    language = fallbacks.language_for(user.language, typed)
    event_ids = [event.id for event in batch]
    command_ids = [m.id for m, command in zip(chat, found, strict=True) if command]

    async with conversations.fenced(deps.pool, claim) as (conn, _):
        waiting = await conversations.pending_command(conn, user.id)
        confirms = waiting == DELETE_COMMAND and found == ["yes"]
        key: FallbackKey | None = None
        body: str | None = None
        if "stop_all" in found and "stop" not in found:
            # Every task, with its follow-ups, questions and approvals; reminders stay.
            stopped = await tasks.open_for_user(conn, user.id)
            for task in stopped:
                locked = await tasks.get(conn, task.id, lock=True)
                if locked is not None and not locked.finished:
                    await task_ops.close(conn, locked, "cancelled")
            body = task_texts.text("stop_all", language, count=str(len(stopped)))
        elif "stop" in found:
            # Replies that still wait are cancelled first, so the text below is the last.
            await outbound.cancel_open(conn, user.id)
            await users.set_status_by_id(conn, user.id, "stopped")
            key = "stopped"
        elif resumed:
            key = "resumed"
        elif "delete" in found:
            key = "delete_confirm"
        elif confirms:
            key = "delete_done"
            await events.insert(
                conn, user_id=user.id, kind=DELETE_EVENT, dedupe_key=f"{DELETE_EVENT}:{user.id}"
            )
        else:
            return NotACommand(commands.NOT_CONFIRMED_NOTE if waiting == DELETE_COMMAND else None)

        if key == "delete_confirm":
            await conversations.set_pending_command(
                conn, user.id, DELETE_COMMAND, minutes=CONFIRM_MINUTES
            )
        else:
            await conversations.clear_pending_command(conn, user.id)
        # A command is not part of the conversation: the model never reads it.
        await messages.mark_as_commands(conn, command_ids or [m.id for m in chat])
        if body is None:
            assert key is not None
            body = fallbacks.fallback_text(key, language)
        draft_id = await outbound.create_draft(conn, user_id=user.id, kind="notice", body=body)
        await events.mark_processed(conn, user.id, event_ids)

    await deps.whatsapp.mark_read(chat[-1].wa_message_id, typing=False)
    status = await outbox.send(draft_id)
    logger.info("User %s: command answered with the text '%s', %s", user.id, key, status)
    if key != "delete_done":
        return 0
    if status == "draft":  # it could not be sent just now: the deletion waits for its tries
        async with deps.pool.acquire() as conn:
            return await outbound.seconds_until_retry(conn, user.id)
    return await delete_now(deps, claim, user)


async def delete_now(deps: "TurnDeps", claim: Claim, user: User) -> float:
    """Handle the ``delete_user`` event: the user and everything stored about them go.

    Raises:
        LockLost: another worker took over; nothing was deleted.
    """
    withdrawn = []
    async with conversations.fenced(deps.pool, claim) as (conn, _):
        if deps.google is not None:  # every Google sign-in, connected or still pending
            items = await conn.fetch(
                "SELECT id FROM vault_items WHERE user_id = $1 AND kind = 'google_token'", user.id
            )
            for item in items:
                withdrawn.append(
                    await deps.google.withdraw(conn, user.id, item["id"], tool="delete_my_data")
                )
        await privacy.delete_user(conn, user, hash_key=deps.data_hash_key)
    logger.warning("User %s asked for it: everything stored about them is deleted", user.id)
    if deps.google is not None:
        for tokens in withdrawn:  # after commit, best effort: the sign-in is already gone here
            await deps.google.revoke(tokens)
    return 0
