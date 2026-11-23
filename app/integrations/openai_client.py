"""OpenAI API integration module using the official AsyncOpenAI SDK."""

from typing import Any

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
)
from openai import (
    AuthenticationError as OpenAIAuthError,
)
from openai import (
    RateLimitError as OpenAIRateLimitError,
)

from app.core.config import Settings
from app.core.exceptions import (
    AuthenticationError,
    OpenAIIntegrationError,
    ProviderNotConfiguredError,
    RateLimitExceededError,
)
from app.core.logging import get_logger
from app.integrations.base import AIGenerationResult, BaseAIClient

logger = get_logger("integrations.openai")


class OpenAIClient(BaseAIClient):
    """Independent OpenAI integration client wrapping official AsyncOpenAI."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: AsyncOpenAI | None = None
        if settings.is_openai_configured:
            self._client = AsyncOpenAI(api_key=settings.OPENAI_API_KEY)

    @property
    def client(self) -> AsyncOpenAI:
        """Return the initialized AsyncOpenAI client or raise error if unconfigured."""
        if not self._client:
            raise ProviderNotConfiguredError("openai")
        return self._client

    async def generate_text(
        self,
        prompt: str,
        model: str | None = None,
        temperature: float | None = None,
    ) -> AIGenerationResult:
        """Generate text using OpenAI Chat Completions API."""
        if not self.settings.is_openai_configured:
            raise ProviderNotConfiguredError("openai")

        target_model = model or self.settings.OPENAI_DEFAULT_MODEL
        logger.info("Executing OpenAI generation using model: %s", target_model)

        params: dict[str, Any] = {
            "model": target_model,
            "messages": [{"role": "user", "content": prompt}],
        }
        if temperature is not None:
            params["temperature"] = temperature

        try:
            response = await self.client.chat.completions.create(**params)
            choice = response.choices[0]
            generated_text = choice.message.content or ""

            usage_dict: dict[str, int] | None = None
            if response.usage:
                usage_dict = {
                    "prompt_tokens": response.usage.prompt_tokens,
                    "completion_tokens": response.usage.completion_tokens,
                    "total_tokens": response.usage.total_tokens,
                }

            return AIGenerationResult(
                text=generated_text,
                provider="openai",
                model=target_model,
                usage=usage_dict,
                raw_response={"id": response.id, "finish_reason": choice.finish_reason},
            )

        except (AuthenticationError, RateLimitExceededError, ProviderNotConfiguredError):
            raise

        except OpenAIAuthError as exc:
            logger.error("OpenAI authentication error: %s", exc)
            raise AuthenticationError(
                "Invalid OpenAI credentials or API key.", details=str(exc)
            ) from exc

        except OpenAIRateLimitError as exc:
            logger.warning("OpenAI rate limit exceeded: %s", exc)
            raise RateLimitExceededError(
                "openai", "OpenAI rate limit reached.", details=str(exc)
            ) from exc

        except (APIConnectionError, APITimeoutError) as exc:
            logger.error("OpenAI network/timeout error: %s", exc)
            raise OpenAIIntegrationError(
                f"Network error communicating with OpenAI: {exc}", status_code=504
            ) from exc

        except APIStatusError as exc:
            logger.error("OpenAI API returned error status %s: %s", exc.status_code, exc.message)
            raise OpenAIIntegrationError(
                f"OpenAI error ({exc.status_code}): {exc.message}",
                status_code=exc.status_code or 502,
                details=exc.body,
            ) from exc

        except Exception as exc:
            logger.exception("Unexpected error in OpenAI generation: %s", exc)
            raise OpenAIIntegrationError(f"Unexpected error: {exc}", status_code=500) from exc

    async def check_connection(self) -> bool:
        """Verify OpenAI API key and connectivity with a shallow models list query."""
        if not self.settings.is_openai_configured or not self._client:
            return False

        try:
            await self._client.models.list()
            return True
        except Exception as exc:
            logger.warning("OpenAI connection check failed: %s", exc)
            return False
