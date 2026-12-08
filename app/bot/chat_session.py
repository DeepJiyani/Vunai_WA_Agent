"""In-memory multi-turn conversation with one provider (used by the CLI and evals)."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from app.bot.prompt_loader import IST, PromptBundle, load_prompt
from app.bot.refusal import DECLINED_PLACEHOLDER, decline_hint
from app.bot.reply import BotReply, ReplyFailure, generate_reply
from app.bot.turn_hint import build_turn_hint
from app.core.config import Settings, get_settings
from app.core.exceptions import ProviderNotConfiguredError
from app.integrations.base import BaseAIClient, ChatMessage, SystemPrompt
from app.services.ai_service import AIService

Clock = Callable[[], datetime]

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
        return await generate_reply(
            self.client,
            self.bundle,
            [*self.history, user_turn],
            now=self.clock(),
            turn_hint=hint,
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
