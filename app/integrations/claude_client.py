"""Anthropic Claude API integration module using the official AsyncAnthropic SDK."""

from anthropic import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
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
from app.integrations.base import AIGenerationResult, BaseAIClient

logger = get_logger("integrations.claude")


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
        if not self.settings.is_anthropic_configured:
            raise ProviderNotConfiguredError("claude")

        target_model = model or self.settings.ANTHROPIC_DEFAULT_MODEL
        logger.info("Executing Claude generation using model: %s", target_model)

        # Anthropic SDK v2+ removed sampling parameters such as temperature on modern models.
        if temperature is not None:
            logger.debug(
                "Ignoring 'temperature' parameter for Anthropic Claude (%s); "
                "sampling parameters are deprecated in modern Anthropic API versions.",
                target_model,
            )

        try:
            response = await self.client.messages.create(
                model=target_model,
                max_tokens=ANTHROPIC_DEFAULT_MAX_TOKENS,
                messages=[{"role": "user", "content": prompt}],
            )

            text_parts: list[str] = []
            for block in response.content:
                if getattr(block, "type", "text") == "text":
                    text_val = getattr(block, "text", None)
                    if isinstance(text_val, str):
                        text_parts.append(text_val)
            generated_text = "\n".join(text_parts)

            usage_dict: dict[str, int] | None = None
            if getattr(response, "usage", None):
                input_tokens = getattr(response.usage, "input_tokens", 0) or 0
                output_tokens = getattr(response.usage, "output_tokens", 0) or 0
                usage_dict = {
                    "prompt_tokens": input_tokens,
                    "completion_tokens": output_tokens,
                    "total_tokens": input_tokens + output_tokens,
                }

            return AIGenerationResult(
                text=generated_text,
                provider="claude",
                model=target_model,
                usage=usage_dict,
                raw_response={
                    "id": getattr(response, "id", None),
                    "stop_reason": getattr(response, "stop_reason", None),
                },
            )

        except (AuthenticationError, RateLimitExceededError, ProviderNotConfiguredError):
            raise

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

        except (APIConnectionError, APITimeoutError) as exc:
            logger.error("Anthropic Claude network/timeout error: %s", exc)
            raise ClaudeIntegrationError(
                f"Network error communicating with Anthropic: {exc}", status_code=504
            ) from exc

        except APIStatusError as exc:
            logger.error(
                "Anthropic Claude API returned error status %s: %s",
                exc.status_code,
                exc.message,
            )
            raise ClaudeIntegrationError(
                f"Anthropic error ({exc.status_code}): {exc.message}",
                status_code=exc.status_code or 502,
                details=exc.body,
            ) from exc

        except Exception as exc:
            logger.exception("Unexpected error in Anthropic Claude generation: %s", exc)
            raise ClaudeIntegrationError(f"Unexpected error: {exc}", status_code=500) from exc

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
