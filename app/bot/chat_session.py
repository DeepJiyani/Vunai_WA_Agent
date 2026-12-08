"""In-memory multi-turn conversation with one provider (used by the CLI and evals)."""

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from app.bot.prompt_loader import IST, PromptBundle, load_prompt
from app.bot.refusal import DECLINED_PLACEHOLDER, FALLBACK_REPLY, decline_hint
from app.bot.turn_hint import build_turn_hint
from app.core.config import Settings, get_settings
from app.core.exceptions import ProviderNotConfiguredError
from app.integrations.base import AIGenerationResult, BaseAIClient, ChatMessage, SystemPrompt
from app.services.ai_service import AIService

Clock = Callable[[], datetime]

_IS_CONFIGURED: dict[str, Callable[[Settings], bool]] = {
    "claude": lambda s: s.is_anthropic_configured,
    "openai": lambda s: s.is_openai_configured,
    "gemini": lambda s: s.is_gemini_configured,
}


def system_clock() -> datetime:
    return datetime.now(IST)


@dataclass(frozen=True)
class BotReply:
    """One bot turn plus the diagnostics needed to evaluate it."""

    text: str
    turn_hint: str
    latency_ms: int
    prompt_version: str
    result: AIGenerationResult


@dataclass
class ChatSession:
    """A conversation between one user and one provider's prompt."""

    client: BaseAIClient
    bundle: PromptBundle
    clock: Clock = system_clock
    history: list[ChatMessage] = field(default_factory=list)

    def reset(self) -> None:
        self.history.clear()

    def system_prompt(self, turn_hint: str = "") -> SystemPrompt:
        return self.bundle.render(now=self.clock(), turn_hint=turn_hint)

    async def send(self, user_text: str) -> BotReply:
        """Add a user message, get the bot's reply and record both in history.

        If the provider declines the message, the bot sends a short decline instead of
        an empty reply. The history keeps the decline, so follow-ups like "why not?"
        make sense, but a placeholder replaces the declined message: kept there, it
        gets every later turn declined too.
        """
        hint = build_turn_hint(self.history, user_text)
        user_turn = ChatMessage(role="user", content=user_text)

        started = time.perf_counter()
        result = await self._generate(hint, user_turn)
        refusal = result.refusal
        if refusal is not None:
            hint = f"{hint} {decline_hint(refusal)}"
            user_turn = ChatMessage(role="user", content=DECLINED_PLACEHOLDER)
            result = await self._generate(hint, user_turn)
        latency_ms = round((time.perf_counter() - started) * 1000)

        reply_text = result.text.strip() or FALLBACK_REPLY
        self.history = [*self.history, user_turn, ChatMessage("assistant", reply_text)]
        return BotReply(
            text=reply_text,
            turn_hint=hint,
            latency_ms=latency_ms,
            prompt_version=self.bundle.version,
            result=result,
        )

    async def _generate(self, hint: str, user_turn: ChatMessage) -> AIGenerationResult:
        return await self.client.generate_chat(
            system=self.system_prompt(hint),
            messages=[*self.history, user_turn],
            options=self.bundle.settings.to_chat_options(),
        )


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
