"""Helpers for tests that run turns or the chat worker against the test database."""

import asyncio
import itertools
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg

from app.agent.tools import default_registry
from app.bot.prompt_loader import load_prompt
from app.core.config import Settings
from app.integrations.base import BaseAIClient
from app.integrations.fake_client import FAKE_MODEL
from app.integrations.llm_limiter import LlmLimiter
from app.memory.embedder import Embedder
from app.messaging.inbound import SaveOutcome, save_message
from app.messaging.parse import InboundMessage
from app.vault.service import Vault
from app.worker.turn import TurnDeps, WhatsApp

_ids = itertools.count(1)
EMBEDDING_DIMENSIONS = 512  # of the fake embeddings: two different words rarely collide
DATA_HASH_KEY = "a-key-for-tests-only-" * 2


async def incoming(
    pool: asyncpg.Pool,
    phone: str,
    text: str | None,
    *,
    type: str = "text",
    reply_to: str | None = None,
    sent_ago: timedelta = timedelta(0),
    waited_seconds: float = 10,
    expect: SaveOutcome = "saved",
    details: dict[str, Any] | None = None,
    vault: Vault | None = None,
) -> str:
    """Save a message as the webhook would; returns its WhatsApp ID.

    The inbox event is dated ``waited_seconds`` back, so the worker sees a user who
    has been quiet long enough to be answered now.
    """
    wa_id = f"wamid.IN{next(_ids)}"
    message = InboundMessage(
        wa_message_id=wa_id,
        phone=phone,
        wa_user_id=None,
        display_name=None,
        sent_at=datetime.now(UTC) - sent_ago,
        type=type,
        text=text,
        reply_to_wa_id=reply_to,
        details=details or {},
    )
    saved = await save_message(pool, message, vault)
    assert saved.outcome == expect
    if saved.outcome == "saved":
        await pool.execute(
            "UPDATE events SET created_at = now() - make_interval(secs => $2) "
            "WHERE message_id = (SELECT id FROM messages WHERE wa_message_id = $1)",
            wa_id,
            waited_seconds,
        )
    return wa_id


def fake_embedder(pool: asyncpg.Pool, model: BaseAIClient) -> Embedder:
    """An embedder on the fake model: no limits, vectors from the words of a text."""
    limiter = LlmLimiter(pool, Settings(_env_file=None).LLM_LIMITS)  # type: ignore[call-arg]
    return Embedder(model, limiter, FAKE_MODEL, EMBEDDING_DIMENSIONS)


def turn_deps(pool: asyncpg.Pool, whatsapp: WhatsApp, model: BaseAIClient) -> TurnDeps:
    embedder = fake_embedder(pool, model)
    return TurnDeps(
        pool=pool,
        whatsapp=whatsapp,
        model=model,
        limiter=embedder.limiter,
        bundle=load_prompt("gemini", model=FAKE_MODEL),
        context_token_budget=14500,
        utility_model=FAKE_MODEL,
        embedder=embedder,
        data_hash_key=DATA_HASH_KEY,
        session_gap=timedelta(minutes=45),
        late_reply_minutes=15,
        doubt_grace_seconds=120,
        registry=default_registry(embedder),
    )


async def until(condition: Callable[[], Awaitable[bool]], timeout: float = 10.0) -> None:
    """Wait until ``condition`` holds; the test fails if it never does."""
    deadline = time.monotonic() + timeout
    while not await condition():
        assert time.monotonic() < deadline, "condition was not met in time"
        await asyncio.sleep(0.02)
