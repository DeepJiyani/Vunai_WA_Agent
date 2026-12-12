"""The Undo button of a Calendar change (Phase 7): ``und:<id>``, handled by code.

The press is taken in one fenced transaction (the undo is marked done, so a second
press does nothing); then Calendar is called; then the answer is drafted.
"""

import re
from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING

from app.core.logging import get_logger
from app.db.repos import conversations, events, messages, outbound, undo
from app.db.repos.conversations import Claim
from app.db.repos.events import Event
from app.db.repos.messages import Inbound
from app.db.repos.users import User
from app.google.api import GoogleApiError
from app.google.calendar import Calendar
from app.messaging.fallbacks import language_for
from app.messaging.outbound import Outbox
from app.vault.google import NotConnected
from app.vault.texts import text
from app.worker.routing import button_id

if TYPE_CHECKING:
    from app.worker.turn import TurnDeps

logger = get_logger("worker.undo")

_UNDO = re.compile(r"^und:(\d+)$")


async def handle(
    deps: "TurnDeps",
    claim: Claim,
    user: User,
    outbox: Outbox,
    batch: Sequence[Event],
    inbound: Sequence[Inbound],
) -> set[int]:
    """Undo presses in ``batch``; returns their event IDs.

    Raises:
        LockLost: another worker took over.
    """
    handled: set[int] = set()
    by_message = {m.id: m for m in inbound}
    language = language_for(user.language, "")
    for event in batch:
        message = by_message.get(event.message_id) if event.message_id else None
        found = button_id(message) if message else None
        match = _UNDO.match(found) if found else None
        if match is None or message is None:
            continue
        handled.add(event.id)
        async with conversations.fenced(deps.pool, claim) as (conn, state):
            await messages.mark_as_commands(conn, [message.id])
            await events.mark_processed(conn, user.id, [event.id])
            offer = await undo.get(conn, user.id, int(match.group(1)), lock=True)
            usable = offer is not None and offer.done_at is None and state.now < offer.expires_at
            if usable and offer is not None:
                await undo.mark_done(conn, offer.id)
        if not usable or offer is None or deps.google is None:
            answer = text("undo_late", language)
        else:
            answer = await _undo(deps, user, offer, language)
        async with conversations.fenced(deps.pool, claim) as (conn, _):
            draft = await outbound.create_draft(conn, user_id=user.id, kind="notice", body=answer)
        await outbox.send(draft)
    return handled


async def _undo(deps: "TurnDeps", user: User, offer: undo.Undo, language: str) -> str:
    assert deps.google is not None
    source = deps.google.token_source(deps.pool, user.id, tool="undo")
    api = Calendar(deps.google.http, deps.google.settings.GOOGLE_API_BASE, source)
    event_id = str(offer.data["event"])
    try:
        if offer.kind == "calendar_create":
            await api.delete(event_id)
        else:
            before = offer.data.get("before", {})
            start = before.get("start")
            end = before.get("end")
            await api.update(
                event_id,
                title=before.get("title"),
                start=datetime.fromisoformat(start) if start else None,
                end=datetime.fromisoformat(end) if end else None,
                timezone=user.timezone,
                place=before.get("place"),
                note=before.get("note"),
            )
    except (NotConnected, GoogleApiError) as exc:
        logger.warning("Undo %s for user %s failed: %s", offer.id, user.id, type(exc).__name__)
        async with deps.pool.acquire() as conn:  # it may be pressed again
            await conn.execute("UPDATE undo_actions SET done_at = NULL WHERE id = $1", offer.id)
        return text("undo_failed", language)
    logger.info("Undo %s done for user %s", offer.id, user.id)
    return text("undone", language, summary=offer.label)
