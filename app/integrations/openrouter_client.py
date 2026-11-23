"""OpenRouter API integration module using asynchronous HTTPX."""

from typing import Any

import httpx

from app.core.config import Settings
from app.core.constants import AI_REQUEST_TIMEOUT, APP_NAME, HEALTH_PROBE_TIMEOUT
from app.core.exceptions import (
    AuthenticationError,
    OpenRouterIntegrationError,
    ProviderNotConfiguredError,
    RateLimitExceededError,
)
from app.core.logging import get_logger
from app.integrations.base import AIGenerationResult, BaseAIClient

logger = get_logger("integrations.openrouter")


class OpenRouterClient(BaseAIClient):
    """Independent OpenRouter integration client using asynchronous HTTPX."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._external_client = client

    def _get_headers(self) -> dict[str, str]:
        """Construct standard OpenRouter authorization and attribution headers."""
        return {
            "Authorization": f"Bearer {self.settings.OPENROUTER_API_KEY}",
            "HTTP-Referer": "https://localhost",
            "X-Title": APP_NAME,
            "Content-Type": "application/json",
        }

    async def generate_text(
        self,
        prompt: str,
        model: str | None = None,
        temperature: float | None = None,
    ) -> AIGenerationResult:
        """Generate text using OpenRouter chat completions endpoint."""
        if not self.settings.is_openrouter_configured:
            raise ProviderNotConfiguredError("openrouter")

        target_model = model or self.settings.OPENROUTER_DEFAULT_MODEL
        logger.info("Executing OpenRouter generation using model: %s", target_model)

        endpoint = f"{self.settings.OPENROUTER_BASE_URL.rstrip('/')}/chat/completions"
        payload: dict[str, Any] = {
            "model": target_model,
            "messages": [{"role": "user", "content": prompt}],
        }
        if temperature is not None:
            payload["temperature"] = temperature

        try:
            # Use provided client or instantiate session
            async with (
                self._external_client
                if self._external_client
                else httpx.AsyncClient(timeout=AI_REQUEST_TIMEOUT)
            ) as http_client:
                response = await http_client.post(
                    endpoint,
                    json=payload,
                    headers=self._get_headers(),
                )

            if response.status_code == 401 or response.status_code == 403:
                logger.error("OpenRouter authentication failed: %s", response.text)
                raise AuthenticationError(
                    "Invalid OpenRouter API key or unauthorized request.",
                    details=response.text,
                )

            if response.status_code == 429:
                logger.warning("OpenRouter rate limit reached: %s", response.text)
                raise RateLimitExceededError("openrouter", details=response.text)

            if response.is_error:
                logger.error(
                    "OpenRouter returned error status %s: %s", response.status_code, response.text
                )
                raise OpenRouterIntegrationError(
                    f"OpenRouter API error ({response.status_code}): {response.text}",
                    status_code=response.status_code,
                    details=response.text,
                )

            data = response.json()
            choice = data["choices"][0]
            generated_text = choice["message"]["content"] or ""

            usage_dict: dict[str, int] | None = None
            if "usage" in data and isinstance(data["usage"], dict):
                usage_dict = {
                    "prompt_tokens": data["usage"].get("prompt_tokens", 0),
                    "completion_tokens": data["usage"].get("completion_tokens", 0),
                    "total_tokens": data["usage"].get("total_tokens", 0),
                }

            return AIGenerationResult(
                text=generated_text,
                provider="openrouter",
                model=target_model,
                usage=usage_dict,
                raw_response={"id": data.get("id"), "model": data.get("model")},
            )

        except (AuthenticationError, RateLimitExceededError, OpenRouterIntegrationError):
            raise

        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            logger.error("Network or timeout error communicating with OpenRouter: %s", exc)
            raise OpenRouterIntegrationError(
                f"Network error communicating with OpenRouter: {exc}",
                status_code=504,
            ) from exc

        except Exception as exc:
            logger.exception("Unexpected error in OpenRouter generation: %s", exc)
            raise OpenRouterIntegrationError(f"Unexpected error: {exc}", status_code=500) from exc

    async def check_connection(self) -> bool:
        """Check OpenRouter API key and connectivity with models probe."""
        if not self.settings.is_openrouter_configured:
            return False

        endpoint = f"{self.settings.OPENROUTER_BASE_URL.rstrip('/')}/models"
        try:
            async with (
                self._external_client
                if self._external_client
                else httpx.AsyncClient(timeout=HEALTH_PROBE_TIMEOUT)
            ) as http_client:
                response = await http_client.get(endpoint, headers=self._get_headers())
                return response.status_code == 200
        except Exception as exc:
            logger.warning("OpenRouter connection check failed: %s", exc)
            return False
