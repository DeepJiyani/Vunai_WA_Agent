"""Embeddings for the memory: one model and one size, through the shared limiter.

Facts are embedded when they are saved or changed, and the user's message when the
facts no longer all fit in the prompt. A fact whose embedding call failed is picked
up later: ``embed_missing`` embeds whatever has no vector of the current model.
"""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass

import asyncpg

from app.core.exceptions import AppException
from app.core.logging import get_logger
from app.db.repos import memory_embeddings
from app.integrations.base import BaseAIClient, EmbedTask
from app.integrations.llm_limiter import LimitedClient, LlmLimiter
from app.integrations.throttle import DailyQuotaExhausted

logger = get_logger("memory.embedder")

MISSING_PER_RUN = 100  # facts embedded by one call of embed_missing, in one request
EMBED_TIMEOUT_S = 20.0  # for the facts of one user, after a change


@dataclass(frozen=True)
class Embedder:
    """The embedding model in use. Every call takes a limiter slot of its own model."""

    client: BaseAIClient
    limiter: LlmLimiter
    model: str
    dimensions: int

    async def embed(
        self, texts: Sequence[str], *, task: EmbedTask, user_id: int | None = None
    ) -> list[list[float]]:
        """One vector per text, in one request.

        Raises:
            IntegrationError: the call failed.
            DailyQuotaExhausted: the embedding model's calls for today are used up.
        """
        client = LimitedClient(self.client, self.limiter, purpose="embed", user_id=user_id)
        return await client.embed(texts, model=self.model, task=task, dimensions=self.dimensions)


async def embed_missing(
    pool: asyncpg.Pool,
    embedder: Embedder,
    *,
    user_id: int | None = None,
    limit: int = MISSING_PER_RUN,
) -> int:
    """Embed facts that have no vector of the current model and size; returns how many.

    The oldest ``limit`` of them, of one user if given. A fact that changed while
    the model worked keeps no vector of its old text: the next run embeds it.

    Raises:
        IntegrationError: the call failed; nothing was saved.
        DailyQuotaExhausted: the embedding model's calls for today are used up.
    """
    async with pool.acquire() as conn:
        facts = await memory_embeddings.missing(
            conn, model=embedder.model, dimensions=embedder.dimensions, limit=limit, user_id=user_id
        )
    if not facts:
        return 0
    vectors = await embedder.embed([fact.text for fact in facts], task="document", user_id=user_id)
    saved = 0
    async with pool.acquire() as conn, conn.transaction():
        for fact, vector in zip(facts, vectors, strict=True):
            saved += await memory_embeddings.save(
                conn, memory_id=fact.id, model=embedder.model, embedding=vector, text=fact.text
            )
    return saved


async def embed_user_facts(pool: asyncpg.Pool, embedder: Embedder, user_id: int) -> int:
    """Embed the user's facts that have no vector, after they were saved or changed.

    A failure is logged, not raised: housekeeping tries again.
    """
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
