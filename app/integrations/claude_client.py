"""Anthropic Claude API integration module using the official AsyncAnthropic SDK."""

from collections.abc import Sequence
from typing import Any

from anthropic import (
    APIConnectionError,
    APIStatusError,
    AsyncAnthropic,
    PermissionDeniedError,
)
from anthropic import (
    AuthenticationError as AnthropicAuthError,
)
from anthropic import (
    RateLimitError as AnthropicRateLimitError,
)

from app.core.config import Settings
from app.core.constants import (
    AI_REQUEST_TIMEOUT,
    ANTHROPIC_DEFAULT_MAX_TOKENS,
    HEALTH_PROBE_TIMEOUT,
)
from app.core.exceptions import (
    AuthenticationError,
    ClaudeIntegrationError,
    ProviderNotConfiguredError,
    RateLimitExceededError,
)
from app.core.logging import get_logger
from app.integrations.base import (
    AIGenerationResult,
    BaseAIClient,
    ChatMessage,
    ChatOptions,
    SystemPrompt,
    Turn,
    chat_only,
)

logger = get_logger("integrations.claude")

# Models that support the server-side refusal fallback: if the model declines a
# request on safety grounds, the API re-runs it on a suitable fallback model.
_FALLBACK_BETA = "server-side-fallback-2026-07-01"
_FALLBACK_CAPABLE_MODELS = frozenset(
    {
        "claude-fable-5-2",
        "claude-fable-5-1",
        "claude-opus-5-5",
        "claude-opus-5",
        "claude-sonnet-5-5",
    }
)


class ClaudeClient(BaseAIClient):
    """Independent Anthropic Claude integration client wrapping official AsyncAnthropic."""

    def __init__(self, settings: Settings, client: AsyncAnthropic | None = None) -> None:
        self.settings = settings
        self._client: AsyncAnthropic | None = client
        if self._client is None and settings.is_anthropic_configured:
            self._client = AsyncAnthropic(
                api_key=settings.ANTHROPIC_API_KEY,
                timeout=AI_REQUEST_TIMEOUT,
            )

    @property
    def client(self) -> AsyncAnthropic:
        """Return the initialized AsyncAnthropic client or raise error if unconfigured."""
        if not self._client:
            raise ProviderNotConfiguredError("claude")
        return self._client

    async def generate_text(
        self,
        prompt: str,
        model: str | None = None,
        temperature: float | None = None,
    ) -> AIGenerationResult:
        """Generate text using Anthropic Messages API."""
        return await self.generate_chat(
            system=None,
            messages=[ChatMessage(role="user", content=prompt)],
            options=ChatOptions(model=model, temperature=temperature),
        )

    async def generate_chat(
        self,
        system: str | SystemPrompt | None,
        messages: Sequence[Turn],
        options: ChatOptions | None = None,
    ) -> AIGenerationResult:
        """Generate a conversational reply using Anthropic Messages API.

        Modern Claude models reject sampling parameters, so ``temperature`` is ignored.
        """
        if not self.settings.is_anthropic_configured:
            raise ProviderNotConfiguredError("claude")

        options = options or ChatOptions()
        target_model = options.model or self.settings.ANTHROPIC_DEFAULT_MODEL
        logger.info("Executing Claude generation using model: %s", target_model)
        if options.temperature is not None:
            logger.debug("Ignoring 'temperature' for Claude model %s.", target_model)

        params: dict[str, Any] = {
            "model": target_model,
            "max_tokens": options.max_tokens or ANTHROPIC_DEFAULT_MAX_TOKENS,
            "messages": [
                {"role": m.role, "content": m.content} for m in chat_only(messages, "claude")
            ],
        }
        if system:
            params["system"] = self._system_blocks(system)
        if options.reasoning_effort is not None:
            params["output_config"] = {"effort": options.reasoning_effort}

        try:
            if target_model in _FALLBACK_CAPABLE_MODELS:
                response = await self.client.beta.messages.create(
                    **params, betas=[_FALLBACK_BETA], fallbacks="default"
                )
            else:
                response = await self.client.messages.create(**params)
        except (AnthropicAuthError, PermissionDeniedError) as exc:
            logger.error("Anthropic Claude authentication error: %s", exc)
            raise AuthenticationError(
                "Invalid Anthropic credentials or API key.", details=str(exc)
            ) from exc
        except AnthropicRateLimitError as exc:
            logger.warning("Anthropic Claude rate limit exceeded: %s", exc)
            raise RateLimitExceededError(
                "claude", "Anthropic Claude rate limit reached.", details=str(exc)
            ) from exc
        except APIConnectionError as exc:  # includes APITimeoutError
            logger.error("Anthropic Claude network/timeout error: %s", exc)
            raise ClaudeIntegrationError(
                f"Network error communicating with Anthropic: {exc}", status_code=504
            ) from exc
        except APIStatusError as exc:
            logger.error(
                "Anthropic Claude API returned error status %s: %s", exc.status_code, exc.message
            )
            raise ClaudeIntegrationError(
                f"Anthropic error ({exc.status_code}): {exc.message}",
                status_code=exc.status_code or 502,
                details=exc.body,
            ) from exc
        except Exception as exc:
            logger.exception("Unexpected error in Anthropic Claude generation: %s", exc)
            raise ClaudeIntegrationError(f"Unexpected error: {exc}", status_code=500) from exc

        stop_reason = getattr(response, "stop_reason", None)
        refusal = self._refusal_category(response) if stop_reason == "refusal" else None
        if refusal:
            logger.warning("Claude declined the request (model %s, %s).", target_model, refusal)

        # With fallbacks, the model that actually answered may differ from the requested one.
        served_model = getattr(response, "model", None)

        return AIGenerationResult(
            text=self._extract_text(response.content),
            provider="claude",
            model=served_model if isinstance(served_model, str) else target_model,
            usage=self._extract_usage(response),
            raw_response={"id": getattr(response, "id", None), "stop_reason": stop_reason},
            refusal=refusal,
        )

    @staticmethod
    def _refusal_category(response: Any) -> str:
        """Category of a safety refusal, from ``stop_details`` when the API provides it."""
        category = getattr(getattr(response, "stop_details", None), "category", None)
        return category if isinstance(category, str) else "unspecified"

    @staticmethod
    def _extract_text(content: Any) -> str:
        """Join text blocks only; thinking and fallback blocks are never shown to users."""
        parts = [
            block.text
            for block in content
            if getattr(block, "type", None) == "text" and isinstance(block.text, str)
        ]
        return "\n".join(parts)

    @staticmethod
    def _system_blocks(system: str | SystemPrompt) -> str | list[dict[str, Any]]:
        """Mark the fixed part of the prompt for caching; the per-turn part follows it."""
        if isinstance(system, str):
            return system
        blocks: list[dict[str, Any]] = [
            {"type": "text", "text": system.fixed, "cache_control": {"type": "ephemeral"}}
        ]
        if system.per_turn:
            blocks.append({"type": "text", "text": system.per_turn})
        return blocks

    @staticmethod
    def _extract_usage(response: Any) -> dict[str, int] | None:
        usage = getattr(response, "usage", None)
        if not usage:
            return None
        input_tokens = getattr(usage, "input_tokens", 0) or 0
        output_tokens = getattr(usage, "output_tokens", 0) or 0
        result = {
            "prompt_tokens": input_tokens,
            "completion_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        }
        # input_tokens excludes cached tokens, which Anthropic reports separately.
        for key, field in (
            ("cache_read_tokens", "cache_read_input_tokens"),
            ("cache_write_tokens", "cache_creation_input_tokens"),
        ):
            value = getattr(usage, field, None)
            if isinstance(value, int) and value:
                result[key] = value
        return result

    async def check_connection(self) -> bool:
        """Verify Anthropic API key and connectivity with a shallow models list query."""
        if not self.settings.is_anthropic_configured or not self._client:
            return False

        try:
            await self._client.models.list(limit=1, timeout=HEALTH_PROBE_TIMEOUT)
            return True
        except Exception as exc:
            logger.warning("Anthropic Claude connection check failed: %s", exc)
            return False
