"""Close one session: keep its summary and what it taught us about the user.

Two calls to the utility model run at the same time. The summary sees both sides of
the conversation. The facts are picked from the user's own messages only. Both
answers are saved in one transaction with the close itself, so a session is either
closed with everything it gave, or still open. The new and changed facts are then
embedded; if that fails the close stands, and the facts are embedded later.

This module knows nothing about the worker: who calls it decides what happens when
it fails.
"""

import asyncio
import dataclasses
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar
from zoneinfo import ZoneInfo

import asyncpg

from app.bot import context
from app.bot.tokens import estimate_tokens
from app.core.exceptions import AppException
from app.core.logging import get_logger
from app.db.repos import conversations, memories, messages, sessions
from app.db.repos.conversations import Claim
from app.db.repos.sessions import Session
from app.integrations.base import BaseAIClient, ChatMessage
from app.integrations.throttle import DailyQuotaExhausted
from app.memory import extractor, summarizer
from app.memory.embedder import Embedder, embed_missing
from app.memory.extractor import FactChange, Said

logger = get_logger("memory.close")

CALLS_TIMEOUT_S = 45.0  # the close holds the user's lock while the model works
EMBED_TIMEOUT_S = 20.0
# The most of a session each call reads, in estimated tokens: its newest part.
CLOSE_INPUT_TOKENS = 12_000
NOTHING_SAID = "nothing to learn"

Item = TypeVar("Item")


@dataclass(frozen=True)
class CloseResult:
    closed: bool  # False: it was closed before, and nothing was written
    summarised: bool = False
    added: int = 0
    replaced: int = 0
    not_stored: int = 0  # checked facts that had no room, or whose fact was gone
    embedded: int = 0  # facts that got their vector now


def newest_that_fit(
    items: Sequence[Item], text_of: Callable[[Item], str], limit: int
) -> list[Item]:
    """The newest of ``items`` (oldest first) that cost at most ``limit`` tokens together."""
    used, start = 0, len(items)
    while start > 0:
        cost = estimate_tokens(text_of(items[start - 1]))
        if used + cost > limit:
            break
        used += cost
        start -= 1
    return list(items[start:])


async def close_session(
    pool: asyncpg.Pool,
    claim: Claim,
    session: Session,
    *,
    utility: BaseAIClient,
    model: str,
    embedder: Embedder,
    timezone: str,
) -> CloseResult:
    """Summary, facts, commit and embeddings for one session of the claimed user.

    ``timezone`` is where the user lives: the dates in the notes are theirs.

    Raises:
        IntegrationError: a call failed or its answer was unusable; nothing was saved.
        DailyQuotaExhausted: the day's calls are used up; nothing was saved.
        TimeoutError: the calls took too long; nothing was saved.
        LockLost: another worker took over; nothing was saved.
    """
    zone = ZoneInfo(timezone)
    async with pool.acquire() as conn:
        rows = await messages.of_session(conn, session.id)
        existing = await memories.list_for_user(conn, session.user_id)

    folded = session.folded_through_id or 0
    turns = [
        ChatMessage(row.role, text)
        for row in rows
        if row.id > folded and (text := context.row_text(row))
    ]
    turns = newest_that_fit(turns, lambda turn: turn.content, CLOSE_INPUT_TOKENS)
    said = [
        Said((row.sent_at or row.created_at).astimezone(zone), text)
        for row in rows
        if row.role == "user" and (text := context.row_text(row))
    ]
    said = newest_that_fit(said, lambda one: one.text, CLOSE_INPUT_TOKENS)
    if not said:
        return await _commit(pool, claim, session, None, [], error=NOTHING_SAID)

    async with asyncio.timeout(CALLS_TIMEOUT_S):
        summary, changes = await _both(
            summarizer.summarise(
                utility,
                model=model,
                rolling_summary=session.rolling_summary,
                turns=turns,
                session_date=session.started_at.astimezone(zone).date(),
            ),
            extractor.extract_facts(utility, model=model, said=said, existing=existing),
        )
    result = await _commit(pool, claim, session, summary, changes)
    if result.added or result.replaced:
        embedded = await _embed_facts(pool, embedder, session.user_id)
        result = dataclasses.replace(result, embedded=embedded)
    return result


async def _embed_facts(pool: asyncpg.Pool, embedder: Embedder, user_id: int) -> int:
    """Embed the user's facts that have no vector. A failure is logged, not raised."""
    try:
        async with asyncio.timeout(EMBED_TIMEOUT_S):
            return await embed_missing(pool, embedder, user_id=user_id)
    except (AppException, DailyQuotaExhausted, TimeoutError) as exc:
        logger.warning(
            "User %s: new facts could not be embedded (%s); housekeeping tries again",
            user_id,
            type(exc).__name__,
        )
        return 0


async def _both(
    summary: Coroutine[Any, Any, str], facts: Coroutine[Any, Any, list[FactChange]]
) -> tuple[str, list[FactChange]]:
    """Run the two calls together; if one fails, the other is stopped."""
    first, second = asyncio.ensure_future(summary), asyncio.ensure_future(facts)
    try:
        return await asyncio.gather(first, second)
    finally:
        first.cancel()
        second.cancel()


async def _commit(
    pool: asyncpg.Pool,
    claim: Claim,
    session: Session,
    summary: str | None,
    changes: Sequence[FactChange],
    *,
    error: str | None = None,
) -> CloseResult:
    """Fenced, one transaction: the close, its summary and every fact change."""
    async with conversations.fenced(pool, claim) as (conn, _):
        if not await sessions.close(conn, session.id, summary=summary, error=error):
            return CloseResult(closed=False)
        room = extractor.MAX_FACTS_PER_USER - await memories.count(conn, session.user_id)
        added = replaced = not_stored = 0
        for change in changes:
            if change.memory_id is not None:
                done = await memories.replace(
                    conn,
                    change.memory_id,
                    user_id=session.user_id,
                    kind=change.kind,
                    text=change.text,
                    importance=change.importance,
                    source_session_id=session.id,
                )
                if done:
                    replaced += 1
                else:
                    not_stored += 1
            elif room > 0:
                await memories.add(
                    conn,
                    user_id=session.user_id,
                    kind=change.kind,
                    text=change.text,
                    importance=change.importance,
                    source_session_id=session.id,
                )
                room -= 1
                added += 1
            else:
                not_stored += 1
    return CloseResult(
        closed=True,
        summarised=summary is not None,
        added=added,
        replaced=replaced,
        not_stored=not_stored,
    )
