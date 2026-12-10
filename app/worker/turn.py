"""One turn for one user: answer their unhandled messages with exactly one reply.

The worker holds the user's lock (``claim``) for the whole turn. Everything written
for the user goes through a fenced transaction, so a worker that lost the lock stops
without leaving anything behind. The reply is saved as a draft, together with marking
exactly the loaded events as handled, before anything is sent.
"""

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

import asyncpg

from app.agent.loop import Limits
from app.agent.registry import Registry
from app.bot import context
from app.bot.prompt_loader import PromptBundle
from app.core import crash_points
from app.core.logging import get_logger
from app.db.repos import agent_runs, conversations, events, messages, outbound, users
from app.db.repos.conversations import Claim
from app.db.repos.messages import Inbound
from app.db.repos.outbound import Kind
from app.integrations.base import BaseAIClient
from app.integrations.llm_limiter import LlmLimiter
from app.memory.embedder import Embedder, embed_user_facts
from app.memory.sessions import attach_messages
from app.messaging import fallbacks
from app.messaging.outbound import Outbox, Sender
from app.worker import agent_turn, command_turn, reminder_turn, session_work

logger = get_logger("worker.turn")

MAX_EVENTS = 20  # handled in one turn; the rest wait for the next
MAX_EVENT_ATTEMPTS = 3  # turns that may start on an event before it gets the fallback


class WhatsApp(Sender, Protocol):
    """What a turn needs of WhatsApp: the sends of the outbox, and the read mark."""

    async def mark_read(self, wa_message_id: str, *, typing: bool = True) -> bool: ...


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class TurnDeps:
    """What a turn needs, built once by the worker."""

    pool: asyncpg.Pool
    whatsapp: WhatsApp
    model: BaseAIClient
    limiter: LlmLimiter
    bundle: PromptBundle
    context_token_budget: int  # the whole input of one chat call
    utility_model: str  # writes the summaries and picks the facts
    embedder: Embedder  # vectors of the facts, and of a message that searches them
    data_hash_key: str  # for the marker a deleted user leaves behind
    session_gap: timedelta  # a longer gap between a user's messages starts a new session
    late_reply_minutes: int
    doubt_grace_seconds: int
    registry: Registry  # the tools the model may use
    agent_limits: Limits = Limits()
    now: Callable[[], datetime] = _utc_now


async def run_turn(deps: TurnDeps, claim: Claim) -> float:
    """Do everything that is due for the claimed user.

    Replies that wait are sent first, then the user's unhandled messages are answered.
    With no message waiting, one session that is due is closed.

    Returns the seconds the user should be left alone afterwards: more than 0 only
    while a reply is waiting to be sent again, because new messages queue behind it.

    Raises:
        LockLost: another worker took over; nothing was left half-done.
    """
    started = time.monotonic()
    async with deps.pool.acquire() as conn:
        user = await users.get(conn, claim.user_id)
    if user is None:  # deleted since the claim
        return 0
    outbox = Outbox(deps.pool, deps.whatsapp, claim, user.phone, deps.doubt_grace_seconds)

    # Replies come first: finish what earlier turns started. If the user wrote again,
    # replies held for the closed 24-hour window may go out now, before the new one.
    async with conversations.fenced(deps.pool, claim) as (conn, _):
        waiting = await events.pending(conn, user.id, limit=MAX_EVENTS)
        served = user.status in users.SERVED_STATUSES
        if not served:  # blocked since their message came
            await events.mark_processed(
                conn, user.id, [e.id for e in waiting], error="user is not served"
            )
            await outbound.cancel_open(conn, user.id)
        elif any(e.kind == "message" for e in waiting):
            await outbound.release_held(conn, user.id)
    if not served:  # their open sessions are closed without a summary
        return await session_work.close_due_session(deps, claim)
    await outbox.send_due()

    async with conversations.fenced(deps.pool, claim) as (conn, _):
        wait = await outbound.seconds_until_retry(conn, user.id)
        if wait > 0:
            return wait  # WhatsApp cannot be reached right now: answers stay in order
        batch = await events.pending(conn, user.id, limit=MAX_EVENTS)
        run = await agent_runs.open_for(conn, user.id)
        if run is not None and run.turns:  # a run stopped midway answers its own messages
            batch = [e for e in batch if e.id in run.event_ids] or batch
        event_ids = [e.id for e in batch]
        inbound: list[Inbound] = []
        session = None
        if batch:
            await events.count_attempt(conn, event_ids)
            inbound = await messages.by_ids(conn, [e.message_id for e in batch if e.message_id])
            session = await attach_messages(conn, user.id, gap=deps.session_gap)
    if not batch:  # no message waits: no model call, no "read" mark
        return await session_work.close_due_session(deps, claim)
    if command_turn.wants_deletion(batch):  # confirmed earlier; its last text is out
        return await command_turn.delete_now(deps, claim, user)
    session_id = session.id if session else None

    # Due reminders and presses of their buttons are code's work, done before the rest.
    done_by_code = await reminder_turn.handle(deps, claim, user, outbox, batch, inbound)
    if done_by_code:
        handled_messages = {e.message_id for e in batch if e.id in done_by_code}
        batch = [e for e in batch if e.id not in done_by_code]
        event_ids = [e.id for e in batch]
        inbound = [m for m in inbound if m.id not in handled_messages]
        if not batch:
            return 0

    chat = [m for m in inbound if m.type not in context.SILENT_TYPES]
    if not chat:  # only reactions and the like: nothing to answer
        await _commit(deps, claim, event_ids, body=None, session_id=session_id)
        return 0
    command = await command_turn.run_command(deps, claim, user, outbox, batch, chat)
    if not isinstance(command, command_turn.NotACommand):
        return command
    await reminder_turn.tell_missed(deps, claim, user, outbox)

    typed = "\n".join(m.text for m in chat if m.text)
    language = fallbacks.language_for(user.language, typed)
    earlier_turns = max(e.attempts for e in batch)  # turns that started on these before
    error: str | None = None
    kind: Kind = "fallback"
    fold_after = facts_changed = False
    run_end: agent_turn.RunEnd | None = None
    if any(e.attempts >= MAX_EVENT_ATTEMPTS for e in batch):
        # Turns on these messages keep dying: stop trying, so they cannot use up the quota.
        error = f"gave up after {MAX_EVENT_ATTEMPTS} attempts"
        logger.error("User %s: events %s %s", user.id, event_ids, error)
        body = await agent_turn.report_after(deps, user.id, "model_failure", language)
    elif not typed:
        await deps.whatsapp.mark_read(chat[-1].wa_message_id, typing=False)
        body = fallbacks.fallback_text("text_only", language)
    else:
        # The read mark and "typing" go out while the model works, not before it.
        read = asyncio.ensure_future(deps.whatsapp.mark_read(chat[-1].wa_message_id, typing=True))
        try:
            outcome = await agent_turn.model_reply(
                deps,
                claim,
                user,
                chat,
                typed,
                language,
                earlier_turns,
                session,
                command.note,
                event_ids,
            )
            await read
        finally:
            read.cancel()  # only matters if the turn was stopped meanwhile
        if isinstance(outcome, agent_turn.RetryLater):
            logger.warning(
                "User %s: the model is overloaded; turn %s runs again in %.0f s",
                user.id,
                earlier_turns + 1,
                outcome.seconds,
            )
            return outcome.seconds  # nothing is committed: the messages stay open
        body, kind, fold_after = outcome.body, outcome.kind, outcome.history_overflowed
        run_end, facts_changed = outcome.run_end, outcome.facts_changed
        crash_points.reached("after_llm")

    draft_id = await _commit(
        deps,
        claim,
        event_ids,
        body=body,
        session_id=session_id,
        kind=kind,
        error=error,
        run_end=run_end,
    )
    crash_points.reached("after_draft")
    status = await outbox.send(draft_id) if draft_id is not None else "none"
    logger.info(
        "User %s: %s to %s message(s), %s, %.1f s",
        user.id,
        kind,
        len(chat),
        status,
        time.monotonic() - started,
    )
    if facts_changed:  # the reply went first; a failure leaves it to housekeeping
        await embed_user_facts(deps.pool, deps.embedder, user.id)
    if fold_after and session is not None:
        await session_work.fold_session(deps, claim, session.id, up_to_id=chat[-1].id)
    return 0


async def _commit(
    deps: TurnDeps,
    claim: Claim,
    event_ids: list[int],
    *,
    body: str | None,
    session_id: int | None,
    kind: Kind = "reply",
    error: str | None = None,
    run_end: agent_turn.RunEnd | None = None,
) -> int | None:
    """Fenced: save the reply as a draft, mark exactly these events handled, and close
    the user's open agent run (as failed when ``run_end`` is None).

    The reply joins the session of the messages it answers.
    """
    async with conversations.fenced(deps.pool, claim) as (conn, _):
        await agent_turn.close_open_run(conn, claim.user_id, run_end)
        draft_id = None
        if body is not None:
            # Fixed texts are not part of the chat history the model sees.
            message_id = None
            if kind == "reply":
                message_id = await messages.insert_reply(
                    conn,
                    user_id=claim.user_id,
                    text=body,
                    session_id=session_id,
                    from_outside=run_end is not None and run_end.read_outside,
                )
            draft_id = await outbound.create_draft(
                conn, user_id=claim.user_id, kind=kind, body=body, message_id=message_id
            )
        # Whatever waited for a YES is off: the user wrote something else.
        await conversations.clear_pending_command(conn, claim.user_id)
        handled = await events.mark_processed(conn, claim.user_id, event_ids, error=error)
        if handled != len(event_ids):
            raise RuntimeError(
                f"user {claim.user_id}: {handled} of {len(event_ids)} events were still open"
            )
        return draft_id
