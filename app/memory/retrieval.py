"""What the bot remembers about a user that may go into one reply.

Facts about who the user is and how they want to be answered are always offered.
The other facts are all offered while they fit their part of the prompt, with no
model call. Only when a user has more than that are the facts searched: by
similarity to the message, or by its words if the embedding call fails.

Every query here is for one user: nobody's facts reach another user's prompt.
"""

import asyncio
import re
from dataclasses import dataclass
from typing import Literal

import asyncpg

from app.bot import context
from app.bot.language import detect_script
from app.core.exceptions import AppException
from app.core.logging import get_logger
from app.db.repos import memories, memory_embeddings
from app.integrations.throttle import DailyQuotaExhausted
from app.memory.embedder import Embedder

logger = get_logger("memory.retrieval")

MAX_SEARCHED = 8  # facts a search may add to one reply
EMBED_TIMEOUT_S = 4.0  # the reply waits for this call
# Cosine similarity below which a fact has nothing to do with the message. Measured
# with gemini-embedding-001 at 768 dimensions on 9 December 2026 (30 facts, 30
# messages in Gujarati, Hindi and English, both scripts): the fact a message needs
# scores 0.65 to 0.74, 84% of the other facts and 96% of all facts against small talk
# score below 0.60. Another embedding model needs its own measurement.
SIMILARITY_FLOOR = 0.60
MIN_LETTERS_TO_SEARCH = 3  # "ok" and an emoji mean nothing to a search
MIN_WORD_CHARS = 3
MAX_WORDS = 12
# Words that are in almost every fact or question and say nothing about its subject.
COMMON_WORDS = frozenset(
    "the and for with has have had are was were not you your that this from what when "
    "where who how why about she her his him they them their our".split()
)
# Gujarati and Devanagari vowel signs are not "word characters" to Python, so the
# two blocks are named: a word in those scripts stays in one piece.
_WORD = re.compile(r"[\w\u0900-\u097F\u0A80-\u0AFF]+")

Method = Literal["none", "all", "similarity", "keywords"]


@dataclass(frozen=True)
class Recalled:
    profile: list[str]  # who the user is, and their preferences: most important first
    memories: list[str]  # other facts, the best for this message first
    method: Method  # how ``memories`` were chosen


def search_words(message: str) -> list[str]:
    """The words of a message worth looking for in the facts, each once."""
    words: list[str] = []
    for word in _WORD.findall(message.lower()):
        if len(word) >= MIN_WORD_CHARS and word not in COMMON_WORDS and word not in words:
            words.append(word)
    return words[:MAX_WORDS]


async def recall(pool: asyncpg.Pool, embedder: Embedder, user_id: int, message: str) -> Recalled:
    """The user's facts for a reply to ``message``.

    Never raises for a failed search: the reply is worth more than its memories.
    """
    async with pool.acquire() as conn:
        facts = await memories.list_for_user(conn, user_id)
    profile = [fact.text for fact in facts if fact.kind != "fact"]
    others = [fact.text for fact in facts if fact.kind == "fact"]
    if not others:
        return Recalled(profile, [], "none")
    if context.facts_fit(others, context.MEMORIES_TOKENS):
        return Recalled(profile, others, "all")
    if detect_script(message).letters < MIN_LETTERS_TO_SEARCH:
        return Recalled(profile, [], "none")

    try:
        async with asyncio.timeout(EMBED_TIMEOUT_S):
            vectors = await embedder.embed([message], task="query", user_id=user_id)
    except (AppException, DailyQuotaExhausted, TimeoutError) as exc:
        logger.warning(
            "User %s: no embedding for the message (%s); searching by words",
            user_id,
            type(exc).__name__,
        )
        async with pool.acquire() as conn:
            found = await memories.with_words(
                conn, user_id, search_words(message), limit=MAX_SEARCHED
            )
        return Recalled(profile, [fact.text for fact in found], "keywords")

    async with pool.acquire() as conn:
        closest = await memory_embeddings.closest(
            conn, user_id=user_id, model=embedder.model, embedding=vectors[0], limit=MAX_SEARCHED
        )
    close_enough = [one.memory.text for one in closest if one.similarity >= SIMILARITY_FLOOR]
    return Recalled(profile, close_enough, "similarity")


async def search(
    pool: asyncpg.Pool, embedder: Embedder, user_id: int, query: str, *, limit: int
) -> list[memories.Memory]:
    """The user's facts about ``query``, with their IDs (the ``recall_memory`` tool).

    Facts of kind ``fact`` are found by similarity, or by words if the embedding call
    fails; who the user is and their preferences are found by the words they share
    with the query, as they are few.

    Raises:
        Nothing for a failed embedding call: the search by words takes over.
    """
    words = search_words(query)
    async with pool.acquire() as conn:
        everything = await memories.list_for_user(conn, user_id)
    about = [
        fact
        for fact in everything
        if fact.kind != "fact" and set(search_words(fact.text)) & set(words)
    ]
    found: list[memories.Memory]
    try:
        async with asyncio.timeout(EMBED_TIMEOUT_S):
            vectors = await embedder.embed([query], task="query", user_id=user_id)
    except (AppException, DailyQuotaExhausted, TimeoutError) as exc:
        logger.warning("User %s: no embedding for a search (%s)", user_id, type(exc).__name__)
        async with pool.acquire() as conn:
            found = await memories.with_words(conn, user_id, words, limit=limit)
    else:
        async with pool.acquire() as conn:
            closest = await memory_embeddings.closest(
                conn, user_id=user_id, model=embedder.model, embedding=vectors[0], limit=limit
            )
        found = [one.memory for one in closest if one.similarity >= SIMILARITY_FLOOR]
    return (about + found)[:limit]
