"""The part of a turn that reminders need, all done by code, never by the model.

- A due reminder (a ``reminder_due`` event) is written as a draft with its buttons and
  its template, stored in the chat history, and sent.
- A press of one of its buttons (``rem:<occurrence>:done|s10|s60``) is handled and
  answered with a fixed text; the press is hidden from the model.
- Reminders missed while the system was off are listed once, before the reply to the
  user's next message.

Each of these writes its draft, marks its inbox events handled and does its change in
one fenced transaction, so a turn that dies half-way does not do any of them twice.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal, cast

from app.core.logging import get_logger
from app.db.pool import Connection
from app.db.repos import conversations, events, messages, outbound, reminders
from app.db.repos.conversations import Claim
from app.db.repos.events import Event
from app.db.repos.messages import Inbound
from app.db.repos.reminders import Occurrence, Reminder
from app.db.repos.users import Language, User
from app.messaging.content import Button, Content, Template, template_param
from app.messaging.fallbacks import clock_time, language_for
from app.messaging.outbound import Outbox
from app.reminders.firing import DUE_EVENT, schedule_occurrence
from app.reminders.schedule import to_local
from app.reminders.texts import TextKey, text

if TYPE_CHECKING:
    from app.worker.turn import TurnDeps

logger = get_logger("worker.reminder_turn")

REMINDER_TEMPLATE = "reminder_v1"
_PRESS = re.compile(r"^rem:(\d+):(done|s10|s60)$")
SNOOZES = {"s10": timedelta(minutes=10), "s60": timedelta(hours=1)}

Action = Literal["done", "s10", "s60"]
BUTTONS: tuple[tuple[Action, TextKey], ...] = (
    ("done", "button_done"),
    ("s10", "button_snooze_10"),
    ("s60", "button_snooze_60"),
)


@dataclass(frozen=True)
class Press:
    """A press of a reminder's button."""

    occurrence_id: int
    action: Action


def press_of(message: Inbound) -> Press | None:
    """The reminder button a message is a press of, or None."""
    payload = message.payload or {}
    button_id = payload.get("reply_id") or payload.get("payload")
    if message.type not in ("interactive", "button") or not isinstance(button_id, str):
        return None
    match = _PRESS.match(button_id)
    if match is None:
        return None
    return Press(int(match.group(1)), cast(Action, match.group(2)))


def reminder_language(user: User, reminder_text: str) -> Language:
    """The language of a reminder's fixed words: the user's setting, else the script
    of the reminder's own text."""
    return language_for(user.language, reminder_text)


def reminder_message(
    reminder: Reminder, occurrence: Occurrence, language: Language
) -> tuple[str, Content]:
    """The text of a due reminder, its buttons, and the template for a closed window."""
    body = text("reminder", language, text=reminder.text)
    if occurrence.outcome == "late":
        late = text("late", language, time=clock_time(occurrence.due_at, reminder.timezone))
        body = f"{body}\n\n{late}"
    buttons = tuple(
        Button(f"rem:{occurrence.id}:{action}", text(key, language)) for action, key in BUTTONS
    )
    template = Template(REMINDER_TEMPLATE, language, (template_param(reminder.text),))
    return body, Content(buttons=buttons, template=template)


async def handle(
    deps: "TurnDeps",
    claim: Claim,
    user: User,
    outbox: Outbox,
    batch: Sequence[Event],
    inbound: Sequence[Inbound],
) -> set[int]:
    """Send the due reminders and answer the presses of their buttons in ``batch``.

    Returns the IDs of the events it handled; the rest of the turn goes on without them.

    Raises:
        LockLost: another worker took over.
    """
    handled: set[int] = set()
    for event in batch:
        if event.kind == DUE_EVENT:
            draft = await _write_due(deps, claim, user, event)
            handled.add(event.id)
            if draft is not None:
                await outbox.send(draft)
    by_message = {m.id: m for m in inbound}
    for event in batch:
        message = by_message.get(event.message_id) if event.message_id else None
        press = press_of(message) if message else None
        if press is None or message is None:
            continue
        draft = await _answer_press(deps, claim, user, event, message, press)
        handled.add(event.id)
        if draft is not None:
            await outbox.send(draft)
    return handled


async def _write_due(deps: "TurnDeps", claim: Claim, user: User, event: Event) -> int | None:
    """Fenced: the reminder's draft, its place in the history, and the event handled."""
    occurrence_id = int((event.payload or {}).get("occurrence_id", 0))
    async with conversations.fenced(deps.pool, claim) as (conn, _):
        occurrence = await reminders.get_occurrence(conn, occurrence_id, user_id=user.id)
        reminder = (
            await reminders.get(conn, occurrence.reminder_id, user_id=user.id)
            if occurrence
            else None
        )
        draft = None
        if occurrence is not None and reminder is not None and reminder.status != "cancelled":
            body, content = reminder_message(
                reminder, occurrence, reminder_language(user, reminder.text)
            )
            message_id = await messages.insert_reply(conn, user_id=user.id, text=body)
            draft = await outbound.create_draft(
                conn,
                user_id=user.id,
                kind="reminder",
                body=body,
                message_id=message_id,
                content=content,
            )
            logger.info(
                "User %s: reminder %s occurrence %s to send", user.id, reminder.id, occurrence.id
            )
        await events.mark_processed(conn, user.id, [event.id])
        return draft


async def _answer_press(
    deps: "TurnDeps", claim: Claim, user: User, event: Event, message: Inbound, press: Press
) -> int | None:
    """Fenced: do what the press asks, hide it from the model, and draft the answer."""
    async with conversations.fenced(deps.pool, claim) as (conn, state):
        await messages.mark_as_commands(conn, [message.id])
        await events.mark_processed(conn, user.id, [event.id])
        occurrence = await reminders.get_occurrence(conn, press.occurrence_id, user_id=user.id)
        reminder = (
            await reminders.get(conn, occurrence.reminder_id, user_id=user.id, lock=True)
            if occurrence
            else None
        )
        if occurrence is None or reminder is None:
            return None  # not one of this user's reminders: nothing to say
        language = reminder_language(user, reminder.text)
        answer = await _apply(conn, reminder, occurrence, press, state.now, language)
        if answer is None:
            return None
        return await outbound.create_draft(conn, user_id=user.id, kind="notice", body=answer)


async def _apply(
    conn: Connection,
    reminder: Reminder,
    occurrence: Occurrence,
    press: Press,
    now: datetime,
    language: Language,
) -> str | None:
    """The change a press makes, and the fixed answer to it (None: nothing to say)."""
    if reminder.status in ("cancelled", "stopped"):
        return text("not_active", language)
    if press.action == "done":
        if not await reminders.mark_done(conn, occurrence.id):
            return None  # pressed before
        return text("done", language)
    when = now.replace(microsecond=0) + SNOOZES[press.action]
    await schedule_occurrence(conn, reminder, when, snoozed=True)
    return text("snoozed", language, time=clock_time(when, reminder.timezone))


async def tell_missed(deps: "TurnDeps", claim: Claim, user: User, outbox: Outbox) -> None:
    """Before the reply to the user's message: list, once, the reminders that were
    missed while the system was off."""
    async with conversations.fenced(deps.pool, claim) as (conn, _):
        missed = await reminders.untold_missed(conn, user.id)
        if not missed:
            return
        language = reminder_language(user, missed[0][1])
        lines = [text("missed_heading", language)]
        for occurrence, reminder_text in missed:
            local = to_local(occurrence.due_at, user.timezone)
            when = f"{local.day} {local:%b}, {clock_time(occurrence.due_at, user.timezone)}"
            lines.append(f"- {reminder_text} ({when})")
        await reminders.mark_told(conn, [occurrence.id for occurrence, _ in missed])
        draft = await outbound.create_draft(
            conn, user_id=user.id, kind="notice", body="\n".join(lines)
        )
    await outbox.send(draft)
