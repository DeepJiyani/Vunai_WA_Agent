"""NVIDIA NIM API integration module using OpenAI-compatible AsyncOpenAI SDK."""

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
    NvidiaNimIntegrationError,
    ProviderNotConfiguredError,
    RateLimitExceededError,
)
from app.core.logging import get_logger
from app.integrations.base import AIGenerationResult, BaseAIClient

logger = get_logger("integrations.nvidia_nim")


class NvidiaNimClient(BaseAIClient):
    """Independent NVIDIA NIM integration client wrapping official AsyncOpenAI."""

    def __init__(self, settings: Settings, client: AsyncOpenAI | None = None) -> None:
        self.settings = settings
        self._client: AsyncOpenAI | None = client
        if self._client is None and settings.is_nvidia_nim_configured:
            self._client = AsyncOpenAI(
                base_url=settings.NVIDIA_NIM_BASE_URL.rstrip("/"),
                api_key=settings.NVIDIA_API_KEY,
            )

    @property
    def client(self) -> AsyncOpenAI:
        """Return the initialized AsyncOpenAI client or raise error if unconfigured."""
        if not self._client:
            raise ProviderNotConfiguredError("nvidia_nim")
        return self._client

    async def generate_text(
        self,
        prompt: str,
        model: str | None = None,
        temperature: float | None = None,
    ) -> AIGenerationResult:
        """Generate text using NVIDIA NIM chat completions endpoint."""
        if not self.settings.is_nvidia_nim_configured:
            raise ProviderNotConfiguredError("nvidia_nim")

        target_model = model or self.settings.NVIDIA_NIM_DEFAULT_MODEL
        logger.info("Executing NVIDIA NIM generation using model: %s", target_model)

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
                provider="nvidia_nim",
                model=target_model,
                usage=usage_dict,
                raw_response={"id": response.id, "finish_reason": choice.finish_reason},
            )

        except (AuthenticationError, RateLimitExceededError, ProviderNotConfiguredError):
            raise

        except OpenAIAuthError as exc:
            logger.error("NVIDIA NIM authentication error: %s", exc)
            raise AuthenticationError(
                "Invalid NVIDIA NIM credentials or API key.", details=str(exc)
            ) from exc

        except OpenAIRateLimitError as exc:
            logger.warning("NVIDIA NIM rate limit exceeded: %s", exc)
            raise RateLimitExceededError(
                "nvidia_nim", "NVIDIA NIM rate limit reached.", details=str(exc)
            ) from exc

        except (APIConnectionError, APITimeoutError) as exc:
            logger.error("NVIDIA NIM network/timeout error: %s", exc)
            raise NvidiaNimIntegrationError(
                f"Network error communicating with NVIDIA NIM: {exc}", status_code=504
            ) from exc

        except APIStatusError as exc:
            logger.error(
                "NVIDIA NIM API returned error status %s: %s", exc.status_code, exc.message
            )
            raise NvidiaNimIntegrationError(
                f"NVIDIA NIM error ({exc.status_code}): {exc.message}",
                status_code=exc.status_code or 502,
                details=exc.body,
            ) from exc

        except Exception as exc:
            logger.exception("Unexpected error in NVIDIA NIM generation: %s", exc)
            raise NvidiaNimIntegrationError(f"Unexpected error: {exc}", status_code=500) from exc

    async def check_connection(self) -> bool:
        """Verify NVIDIA NIM API key and connectivity with a shallow models query."""
        if not self.settings.is_nvidia_nim_configured or not self._client:
            return False

        try:
            await self._client.models.list()
            return True
        except Exception as exc:
            logger.warning("NVIDIA NIM connection check failed: %s", exc)
            return False
