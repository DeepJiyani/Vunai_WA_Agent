"""In-memory multi-turn conversation with one provider (used by the CLI and evals).

With ``tools``, every message goes through the agent loop as in the worker: the model
may use the tools, on a database of the session's own (a throwaway schema of the test
database), and the journal is kept in memory.
"""

import dataclasses
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

import asyncpg

from app.agent.journal import MemoryJournal
from app.agent.loop import AgentLoop, Limits
from app.agent.registry import Registry, ToolScope
from app.bot.prompt_loader import IST, PromptBundle, format_now, load_prompt
from app.bot.refusal import DECLINED_PLACEHOLDER, decline_hint
from app.bot.reply import BotReply, ReplyFailure, generate_reply
from app.bot.turn_hint import build_turn_hint
from app.core.config import Settings, get_settings
from app.core.exceptions import ProviderNotConfiguredError
from app.integrations.base import BaseAIClient, ChatMessage, SystemPrompt, Turn
from app.messaging.fallbacks import language_for
from app.services.ai_service import AIService

Clock = Callable[[], datetime]


@dataclass(frozen=True)
class SessionTools:
    """The tools a session may use, for one user of a database of its own."""

    registry: Registry
    pool: asyncpg.Pool
    user_id: int
    timezone: str = "Asia/Kolkata"
    limits: Limits = Limits()


_IS_CONFIGURED: dict[str, Callable[[Settings], bool]] = {
    "claude": lambda s: s.is_anthropic_configured,
    "openai": lambda s: s.is_openai_configured,
    "gemini": lambda s: s.is_gemini_configured,
}


def system_clock() -> datetime:
    return datetime.now(IST)


@dataclass
class ChatSession:
    """A conversation between one user and one provider's prompt."""

    client: BaseAIClient
    bundle: PromptBundle
    clock: Clock = system_clock
    history: list[ChatMessage] = field(default_factory=list)
    tools: SessionTools | None = None
    last_calls: list[str] = field(default_factory=list)  # "name: status" of the last reply

    def reset(self) -> None:
        self.history.clear()

    def system_prompt(self, turn_hint: str = "") -> SystemPrompt:
        return self.bundle.render(now=self.clock(), turn_hint=turn_hint)

    async def send(self, user_text: str) -> BotReply:
        """Add a user message, get the bot's reply and record both in history.

        If a safety filter blocks the message, the bot asks once more for a short
        decline. The history keeps the decline, so follow-ups like "why not?" make
        sense, but a placeholder replaces the blocked message: kept there, it gets
        every later turn blocked too.

        Raises:
            ReplyFailure: no usable reply. The history is unchanged, so the same
                message can be sent again.
        """
        hint = build_turn_hint(self.history, user_text)
        user_turn = ChatMessage(role="user", content=user_text)
        try:
            reply = await self._reply(user_turn, hint)
        except ReplyFailure as failure:
            if failure.kind != "blocked":
                raise
            user_turn = ChatMessage(role="user", content=DECLINED_PLACEHOLDER)
            category = failure.result.refusal or "unspecified"
            reply = await self._reply(user_turn, f"{hint} {decline_hint(category)}")

        self.history = [*self.history, user_turn, ChatMessage("assistant", reply.text)]
        return reply

    async def _reply(self, user_turn: ChatMessage, hint: str) -> BotReply:
        if self.tools is None:
            return await generate_reply(
                self.client,
                self.bundle,
                [*self.history, user_turn],
                now=self.clock(),
                turn_hint=hint,
            )
        return await self._agent_reply(self.tools, user_turn, hint)

    async def _agent_reply(
        self, tools: SessionTools, user_turn: ChatMessage, hint: str
    ) -> BotReply:
        """The reply through the agent loop: the last model answer, with the run's text."""
        now = self.clock()
        history = [*self.history, user_turn]
        specs = tools.registry.specs() or None
        answers: list[BotReply] = []

        async def step(turns: Sequence[Turn], note: str | None) -> BotReply:
            reply = await generate_reply(
                self.client,
                self.bundle,
                [*history, *turns],
                now=now,
                turn_hint="\n\n".join(part for part in (hint, note) if part),
                tools=specs,
                tool_choice="none" if note else "auto",
            )
            answers.append(reply)
            return reply

        journal = MemoryJournal(tools.pool)
        loop = AgentLoop(
            model=step,
            registry=tools.registry,
            journal=journal,
            scope=ToolScope(
                pool=tools.pool,
                user_id=tools.user_id,
                session_id=None,
                now=now.astimezone(ZoneInfo(tools.timezone)),
                timezone=tools.timezone,
            ),
            language=language_for(None, user_turn.content),
            limits=tools.limits,
            known_text="\n".join([format_now(now), *(m.content for m in history)]),
        )
        started = time.perf_counter()
        result = await loop.run()
        self.last_calls = [
            f"{call.call.name}: {call.status}"
            for step_ in journal.state.steps
            for call in step_.calls
        ]
        latency_ms = round((time.perf_counter() - started) * 1000)
        return dataclasses.replace(answers[-1], text=result.text, latency_ms=latency_ms)


def create_session(
    provider: str,
    model: str | None = None,
    clock: Clock = system_clock,
    settings: Settings | None = None,
) -> ChatSession:
    """Build a session for ``provider`` using its prompt folder and API credentials.

    Only the selected provider is validated; other providers' keys may be missing.
    """
    bundle = load_prompt(provider, model)
    settings = settings or get_settings()
    if not _IS_CONFIGURED[provider](settings):
        raise ProviderNotConfiguredError(provider)
    client = AIService(settings).get_provider_client(provider)
    return ChatSession(client=client, bundle=bundle, clock=clock)
