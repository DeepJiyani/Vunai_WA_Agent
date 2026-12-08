"""Application service for orchestrating independent AI provider integrations."""

import asyncio
from typing import Any

from app.core.config import Settings
from app.core.exceptions import ProviderNotFoundError
from app.core.logging import get_logger
from app.integrations.base import AIGenerationResult, BaseAIClient
from app.integrations.claude_client import ClaudeClient
from app.integrations.fake_client import FakeClient
from app.integrations.gemini_client import GeminiClient
from app.integrations.nvidia_nim_client import NvidiaNimClient
from app.integrations.openai_client import OpenAIClient
from app.integrations.openrouter_client import OpenRouterClient

logger = get_logger("services.ai")


class AIService:
    """Service managing direct AI provider resolution and invocation without automatic fallbacks."""

    def __init__(
        self,
        settings: Settings,
        openai_client: BaseAIClient | None = None,
        gemini_client: BaseAIClient | None = None,
        openrouter_client: BaseAIClient | None = None,
        nvidia_nim_client: BaseAIClient | None = None,
        claude_client: BaseAIClient | None = None,
    ) -> None:
        self.settings = settings
        self._openai_client = openai_client or OpenAIClient(settings)
        self._gemini_client = gemini_client or GeminiClient(settings)
        self._openrouter_client = openrouter_client or OpenRouterClient(settings)
        self._nvidia_nim_client = nvidia_nim_client or NvidiaNimClient(settings)
        self._claude_client = claude_client or ClaudeClient(settings)
        self._fake_client = FakeClient()

    def get_provider_client(self, provider: str) -> BaseAIClient:
        """Resolve the client instance corresponding to the given provider name.

        Args:
            provider: Identifier of the provider
                (openai, gemini, openrouter, nvidia_nim, claude, or fake when the
                LLM_PROVIDER setting allows it).

        Returns:
            BaseAIClient: The initialized provider client.

        Raises:
            ProviderNotFoundError: If provider name is unknown.
        """
        normalized = provider.strip().lower()
        if normalized == "openai":
            return self._openai_client
        if normalized == "gemini":
            return self._gemini_client
        if normalized == "openrouter":
            return self._openrouter_client
        if normalized in ("nvidia_nim", "nvidia"):
            return self._nvidia_nim_client
        if normalized in ("claude", "anthropic"):
            return self._claude_client
        if normalized == "fake" and self.settings.LLM_PROVIDER == "fake":
            return self._fake_client

        logger.warning("Requested invalid provider identifier: %s", provider)
        raise ProviderNotFoundError(provider)

    async def generate_text(
        self,
        provider: str,
        prompt: str,
        model: str | None = None,
        temperature: float | None = None,
    ) -> AIGenerationResult:
        """Directly delegate text generation to the requested provider.

        Strictly avoids automatic fallback; any error from the provider is directly propagated.
        """
        client = self.get_provider_client(provider)
        return await client.generate_text(prompt=prompt, model=model, temperature=temperature)

    async def check_all_connections(self) -> dict[str, bool]:
        """Perform concurrent connection checks across all configured AI providers."""
        results = await asyncio.gather(
            self._openai_client.check_connection(),
            self._gemini_client.check_connection(),
            self._openrouter_client.check_connection(),
            self._nvidia_nim_client.check_connection(),
            self._claude_client.check_connection(),
            return_exceptions=True,
        )

        def _is_ok(res: Any) -> bool:
            return isinstance(res, bool) and res is True

        return {
            "openai": _is_ok(results[0]),
            "gemini": _is_ok(results[1]),
            "openrouter": _is_ok(results[2]),
            "nvidia_nim": _is_ok(results[3]),
            "claude": _is_ok(results[4]),
        }
