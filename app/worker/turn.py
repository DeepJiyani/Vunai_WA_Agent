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

from app.bot import context
from app.bot.prompt_loader import PromptBundle
from app.bot.reply import generate_reply
from app.core import crash_points
from app.core.exceptions import AppException
from app.core.logging import get_logger
from app.db.repos import conversations, events, messages, outbound, sessions, users
from app.db.repos.conversations import Claim
from app.db.repos.messages import Inbound
from app.db.repos.outbound import Kind
from app.db.repos.sessions import Session
from app.db.repos.users import User
from app.integrations.base import BaseAIClient
from app.integrations.llm_limiter import DailyLimitReached, LlmLimiter, quota_day
from app.integrations.throttle import DailyQuotaExhausted
from app.integrations.whatsapp_client import SendOutcome
from app.memory import retrieval
from app.memory.embedder import Embedder
from app.memory.sessions import attach_messages
from app.messaging import commands, fallbacks
from app.messaging.outbound import Outbox
from app.worker import command_turn, model_call, session_work

logger = get_logger("worker.turn")

MAX_EVENTS = 20  # handled in one turn; the rest wait for the next
MAX_EVENT_ATTEMPTS = 3  # turns that may start on an event before it gets the fallback
# When the model is overloaded the turn ends without a reply and runs again: after
# the first failed turn in 30 seconds, after the second in 90. The third is the last.
OVERLOAD_WAITS_S = (30.0, 90.0)


class WhatsApp(Protocol):
    async def send_text(self, to: str, body: str, *, ref: str | None = None) -> SendOutcome: ...

    async def mark_read(self, wa_message_id: str, *, typing: bool = True) -> bool: ...


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class RetryLater:
    """The model is overloaded: keep the messages open and run the turn again."""

    seconds: float


@dataclass(frozen=True)
class Answer:
    """What the user gets for this turn."""

    body: str
    kind: Kind
    history_overflowed: bool = False  # older turns did not fit: fold them after the send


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

    chat = [m for m in inbound if m.type not in context.SILENT_TYPES]
    if not chat:  # only reactions and the like: nothing to answer
        await _commit(deps, claim, event_ids, body=None, session_id=session_id)
        return 0
    command = await command_turn.run_command(deps, claim, user, outbox, batch, chat)
    if not isinstance(command, command_turn.NotACommand):
        return command

    typed = "\n".join(m.text for m in chat if m.text)
    language = fallbacks.language_for(user.language, typed)
    earlier_turns = max(e.attempts for e in batch)  # turns that started on these before
    error: str | None = None
    kind: Kind = "fallback"
    fold_after = False
    if any(e.attempts >= MAX_EVENT_ATTEMPTS for e in batch):
        # Turns on these messages keep dying: stop trying, so they cannot use up the quota.
        error = f"gave up after {MAX_EVENT_ATTEMPTS} attempts"
        logger.error("User %s: events %s %s", user.id, event_ids, error)
        body = fallbacks.fallback_text("model_failure", language)
    elif not typed:
        await deps.whatsapp.mark_read(chat[-1].wa_message_id, typing=False)
        body = fallbacks.fallback_text("text_only", language)
    else:
        # The read mark and "typing" go out while the model works, not before it.
        read = asyncio.ensure_future(deps.whatsapp.mark_read(chat[-1].wa_message_id, typing=True))
        try:
            outcome = await _model_reply(
                deps, user, chat, typed, language, earlier_turns, session, command.note
            )
            await read
        finally:
            read.cancel()  # only matters if the turn was stopped meanwhile
        if isinstance(outcome, RetryLater):
            logger.warning(
                "User %s: the model is overloaded; turn %s runs again in %.0f s",
                user.id,
                earlier_turns + 1,
                outcome.seconds,
            )
            return outcome.seconds  # nothing is committed: the messages stay open
        body, kind, fold_after = outcome.body, outcome.kind, outcome.history_overflowed
        crash_points.reached("after_llm")

    draft_id = await _commit(
        deps, claim, event_ids, body=body, session_id=session_id, kind=kind, error=error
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
    if fold_after and session is not None:
        await session_work.fold_session(deps, claim, session.id, up_to_id=chat[-1].id)
    return 0


async def _model_reply(
    deps: TurnDeps,
    user: User,
    chat: list[Inbound],
    typed: str,
    language: users.Language,
    earlier_turns: int,
    session: Session | None,
    command_note: str | None,
) -> Answer | RetryLater:
    """The model's reply, a fixed text if it cannot give one, or "try again later".

    The first turn on a message tries the model up to three times within seconds.
    A later turn, which only runs because the model was overloaded, tries once.
    """
    latest = chat[-1]
    async with deps.pool.acquire() as conn:
        rows = await messages.open_history(conn, user.id, up_to_id=latest.id)
        previous = await sessions.latest_summarised(conn, user.id)
        quoted = None
        if latest.reply_to_wa_id:
            quoted = await messages.quoted_text(conn, user.id, latest.reply_to_wa_id)
    recalled = await retrieval.recall(deps.pool, deps.embedder, user.id, typed)
    now = deps.now()
    remembered = context.MemoryView(
        profile=recalled.profile,
        memories=recalled.memories,
        previous_summary=previous.summary if previous else None,
        previous_ended_at=previous.last_message_at if previous else None,
        rolling_summary=session.rolling_summary if session else None,
    )
    built = context.build_context(
        rows,
        {m.id for m in chat},
        remembered,
        deps.bundle,
        budget=deps.context_token_budget,
        now=now,
    )
    history = built.history
    notes = context.turn_notes(
        history,
        typed,
        [
            context.delay_note(now, latest.sent_at, deps.late_reply_minutes),
            context.quoted_note(quoted) if quoted else None,
            command_note,
            commands.privacy_hint(typed),
        ],
    )
    client = model_call.chat_client(deps.model, deps.limiter, user.id)
    try:
        reply = await model_call.reply_with_retries(
            lambda: generate_reply(
                client, deps.bundle, history, now=now, turn_hint=notes, memory=built.memory_block
            ),
            attempts=model_call.MODEL_ATTEMPTS if earlier_turns == 0 else 1,
        )
    except DailyQuotaExhausted as exc:
        resets_at = exc.resets_at if isinstance(exc, DailyLimitReached) else quota_day(now)[1]
        logger.warning("User %s: the model's calls for today are used up", user.id)
        time = fallbacks.clock_time(resets_at, user.timezone)
        return Answer(fallbacks.fallback_text("daily_limit", language, time=time), "fallback")
    except AppException as exc:
        if model_call.is_overload(exc) and earlier_turns < len(OVERLOAD_WAITS_S):
            return RetryLater(OVERLOAD_WAITS_S[earlier_turns])
        logger.error("User %s: no reply from the model (%s)", user.id, exc.error_code)
        return Answer(fallbacks.fallback_text("model_failure", language), "fallback")
    return Answer(reply.text, "reply", history_overflowed=bool(built.left_out_ids))


async def _commit(
    deps: TurnDeps,
    claim: Claim,
    event_ids: list[int],
    *,
    body: str | None,
    session_id: int | None,
    kind: Kind = "reply",
    error: str | None = None,
) -> int | None:
    """Fenced: save the reply as a draft and mark exactly these events handled.

    The reply joins the session of the messages it answers.
    """
    async with conversations.fenced(deps.pool, claim) as (conn, _):
        draft_id = None
        if body is not None:
            # Fixed texts are not part of the chat history the model sees.
            message_id = None
            if kind == "reply":
                message_id = await messages.insert_reply(
                    conn, user_id=claim.user_id, text=body, session_id=session_id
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
