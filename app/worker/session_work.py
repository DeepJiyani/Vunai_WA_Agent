"""Session work for a claimed user: fold a long session, close one that is due.

A fold runs right after a reply, when the session's turns no longer fit the prompt.

A close runs when the claim query finds a user with a due session: once they have
been quiet for two minutes, after every waiting message and reply. It keeps the
session's summary and the facts it taught us (``app.memory.close``). Every path of a
close either closes the session or moves its next try forward, so a session is never
claimed again and again.
"""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from app.bot import context
from app.bot.language import detect_script
from app.bot.tokens import estimate_tokens
from app.core.exceptions import AppException
from app.core.logging import get_logger
from app.db.repos import conversations, events, messages, sessions, users
from app.db.repos.conversations import Claim
from app.db.repos.messages import HistoryMessage
from app.integrations.base import ChatMessage
from app.integrations.llm_limiter import DailyLimitReached, LimitedClient, quota_day
from app.integrations.throttle import DailyQuotaExhausted
from app.memory import summarizer
from app.memory.close import close_session

if TYPE_CHECKING:
    from app.worker.turn import TurnDeps

logger = get_logger("worker.session")

# A due session is closed only when the user has written nothing for this long, so
# the close does not delay a reply to someone who has just come back.
CLOSE_QUIET_SECONDS = 120.0
# A user who typed fewer letters than this in a whole session ("ok", "hi") told us nothing.
MIN_LETTERS_TO_LEARN = 20
# A close that fails is tried again: the first try is followed by the second after
# 2 minutes, the second by the third after 10. The third is the last; if it dies
# without an answer, the session is closed without a summary an hour later.
CLOSE_RETRY_WAITS = (timedelta(minutes=2), timedelta(minutes=10), timedelta(hours=1))
MAX_CLOSE_ATTEMPTS = len(CLOSE_RETRY_WAITS)
AFTER_QUOTA_RESET = timedelta(minutes=1)  # a close that waits for the next quota day

# A fold holds the user's lock, so it may not take long.
FOLD_TIMEOUT_S = 20.0
MAX_FOLD_FAILURES = 3  # in a row; after that the session is no longer folded
# After a fold this much of the session's newest messages stays as it was written:
# about half of what the prompt has room for, so the next fold is 40 to 60 messages away.
RAW_AFTER_FOLD_TOKENS = 1_200
FOLD_INPUT_TOKENS = 3_000  # the most one fold reads; what is left waits for the next one


def worth_learning(user_texts: list[str]) -> bool:
    """Whether the user wrote enough in a session for a summary and facts."""
    letters = sum(detect_script(text).letters for text in user_texts)
    return letters >= MIN_LETTERS_TO_LEARN


async def close_due_session(deps: "TurnDeps", claim: Claim) -> float:
    """Close one due session of the claimed user, or move its next try.

    Returns the seconds to leave the user alone afterwards.

    Raises:
        LockLost: another worker took over; nothing was written.
    """
    async with conversations.fenced(deps.pool, claim) as (conn, state):
        session = await sessions.next_due(conn, claim.user_id)
        if session is None:
            return 0
        if await events.pending(conn, claim.user_id, limit=1):
            return 0  # a message came in meanwhile: it is answered first
        user = await users.get(conn, claim.user_id)
        reason = None
        if user is None or user.status not in users.SERVED_STATUSES:
            reason = "user is not served"
        elif not worth_learning(await messages.user_texts(conn, session.id)):
            reason = "nothing to learn"
        elif session.close_attempts >= MAX_CLOSE_ATTEMPTS:  # the last try died half-way
            reason = f"no summary after {MAX_CLOSE_ATTEMPTS} attempts"
        if user is None or reason is not None:
            await sessions.close(conn, session.id, summary=None, error=reason)
            logger.info("User %s: session %s closed (%s)", claim.user_id, session.id, reason)
            return 0
        attempt = await sessions.count_close_attempt(
            conn, session.id, retry_at=state.now + CLOSE_RETRY_WAITS[session.close_attempts]
        )

    client = LimitedClient(deps.model, deps.limiter, purpose="memory", user_id=claim.user_id)
    try:
        result = await close_session(
            deps.pool,
            claim,
            session,
            utility=client,
            model=deps.utility_model,
            embedder=deps.embedder,
            timezone=user.timezone,
        )
    except DailyQuotaExhausted as exc:
        # Nobody's fault and no use trying before the reset: the try does not count.
        resets_at = (
            exc.resets_at if isinstance(exc, DailyLimitReached) else quota_day(datetime.now(UTC))[1]
        )
        async with conversations.fenced(deps.pool, claim) as (conn, _):
            await sessions.wait_to_close(conn, session.id, until=resets_at + AFTER_QUOTA_RESET)
        logger.warning(
            "User %s: no calls left today to close session %s", claim.user_id, session.id
        )
        return 0
    except (AppException, TimeoutError) as exc:
        failure = exc.error_code if isinstance(exc, AppException) else "timeout"
        if attempt < MAX_CLOSE_ATTEMPTS:
            logger.warning(
                "User %s: close of session %s failed (%s), attempt %s; it is tried again",
                claim.user_id,
                session.id,
                failure,
                attempt,
            )
            return 0
        reason = f"no summary after {attempt} attempts ({failure})"
        async with conversations.fenced(deps.pool, claim) as (conn, _):
            await sessions.close(conn, session.id, summary=None, error=reason)
        logger.error(
            "User %s: session %s closed without a summary or facts: %s",
            claim.user_id,
            session.id,
            reason,
        )
        return 0
    logger.info(
        "User %s: session %s closed: %s fact(s) added, %s replaced, %s not stored, %s embedded",
        claim.user_id,
        session.id,
        result.added,
        result.replaced,
        result.not_stored,
        result.embedded,
    )
    return 0


def rows_to_fold(rows: Sequence[HistoryMessage]) -> list[HistoryMessage]:
    """The oldest of a session's unfolded messages (oldest first) that a fold takes."""
    costs = [estimate_tokens(context.row_text(row) or "") for row in rows]
    keep_from, raw = len(rows), 0
    while keep_from > 0 and raw + costs[keep_from - 1] <= RAW_AFTER_FOLD_TOKENS:
        keep_from -= 1
        raw += costs[keep_from]
    taken: list[HistoryMessage] = []
    used = 0
    for row, cost in zip(rows[:keep_from], costs, strict=False):
        if taken and used + cost > FOLD_INPUT_TOKENS:
            break
        taken.append(row)
        used += cost
    # End on a reply, so what stays raw starts with a message of the user.
    while taken and len(taken) < len(rows) and rows[len(taken)].role == "assistant":
        taken.append(rows[len(taken)])
    return taken


async def fold_session(deps: "TurnDeps", claim: Claim, session_id: int, *, up_to_id: int) -> None:
    """Move the session's older turns into its running notes (one utility-model call).

    ``up_to_id`` is the newest message the turn answered: later ones are not touched.
    A fold that fails changes nothing: the prompt simply holds less history, and the
    fold is tried again after the next reply, three times at most.

    Raises:
        LockLost: another worker took over; nothing was written.
    """
    async with deps.pool.acquire() as conn:
        session = await sessions.get(conn, session_id)
        if session is None or session.closed_at is not None:
            return
        if session.fold_failures >= MAX_FOLD_FAILURES:
            return
        rows = await messages.open_history(
            conn, claim.user_id, up_to_id=up_to_id, session_id=session_id
        )
    taken = rows_to_fold(rows)
    turns = [ChatMessage(row.role, text) for row in taken if (text := context.row_text(row))]
    if not turns:
        return

    client = LimitedClient(deps.model, deps.limiter, purpose="memory", user_id=claim.user_id)
    try:
        async with asyncio.timeout(FOLD_TIMEOUT_S):
            notes = await summarizer.fold(
                client,
                model=deps.utility_model,
                rolling_summary=session.rolling_summary,
                turns=turns,
            )
    except DailyQuotaExhausted:
        logger.warning("User %s: no calls left today to fold session %s", claim.user_id, session_id)
        return
    except (AppException, TimeoutError) as exc:
        async with conversations.fenced(deps.pool, claim) as (conn, _):
            failures = await sessions.count_fold_failure(conn, session_id)
        logger.warning(
            "User %s: fold of session %s failed (%s), %s in a row",
            claim.user_id,
            session_id,
            type(exc).__name__,
            failures,
        )
        return
    async with conversations.fenced(deps.pool, claim) as (conn, _):
        await sessions.save_fold(
            conn, session_id, rolling_summary=notes, folded_through_id=taken[-1].id
        )
    logger.info("User %s: folded %s messages of session %s", claim.user_id, len(taken), session_id)
