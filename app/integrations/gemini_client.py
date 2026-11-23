"""Google Gemini API integration module using the official google-genai SDK."""

from google import genai
from google.genai import errors, types

from app.core.config import Settings
from app.core.exceptions import (
    AuthenticationError,
    GeminiIntegrationError,
    ProviderNotConfiguredError,
    RateLimitExceededError,
)
from app.core.logging import get_logger
from app.integrations.base import AIGenerationResult, BaseAIClient

logger = get_logger("integrations.gemini")


class GeminiClient(BaseAIClient):
    """Independent Google Gemini integration client wrapping official google-genai async SDK."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: genai.Client | None = None
        if settings.is_gemini_configured:
            self._client = genai.Client(api_key=settings.GEMINI_API_KEY)

    @property
    def client(self) -> genai.Client:
        """Return the initialized google-genai client or raise error if unconfigured."""
        if not self._client:
            raise ProviderNotConfiguredError("gemini")
        return self._client

    async def generate_text(
        self,
        prompt: str,
        model: str | None = None,
        temperature: float | None = None,
    ) -> AIGenerationResult:
        """Generate text using Google Gemini generate_content async API."""
        if not self.settings.is_gemini_configured:
            raise ProviderNotConfiguredError("gemini")

        target_model = model or self.settings.GEMINI_DEFAULT_MODEL
        logger.info("Executing Gemini generation using model: %s", target_model)

        gen_config = (
            types.GenerateContentConfig(temperature=temperature)
            if temperature is not None
            else None
        )

        try:
            response = await self.client.aio.models.generate_content(
                model=target_model,
                contents=prompt,
                config=gen_config,
            )

            generated_text = response.text or ""

            usage_dict: dict[str, int] | None = None
            if hasattr(response, "usage_metadata") and response.usage_metadata:
                usage_meta = response.usage_metadata
                usage_dict = {
                    "prompt_tokens": getattr(usage_meta, "prompt_token_count", 0) or 0,
                    "candidates_tokens": getattr(usage_meta, "candidates_token_count", 0) or 0,
                    "total_tokens": getattr(usage_meta, "total_token_count", 0) or 0,
                }

            candidates = getattr(response, "candidates", None)
            finish_reason = None
            if candidates and len(candidates) > 0:
                finish_reason = getattr(candidates[0], "finish_reason", None)

            return AIGenerationResult(
                text=generated_text,
                provider="gemini",
                model=target_model,
                usage=usage_dict,
                raw_response={"finish_reason": finish_reason} if finish_reason else None,
            )

        except (AuthenticationError, RateLimitExceededError, ProviderNotConfiguredError):
            raise

        except errors.APIError as exc:
            status_code = getattr(exc, "code", 502) or 502
            message = getattr(exc, "message", str(exc))

            if status_code in (401, 403):
                logger.error("Gemini authentication failure: %s", message)
                raise AuthenticationError(
                    f"Google Gemini authentication failed: {message}"
                ) from exc
            if status_code == 429:
                logger.warning("Gemini rate limit exceeded: %s", message)
                raise RateLimitExceededError(
                    "gemini", f"Google Gemini rate limit reached: {message}"
                ) from exc

            logger.error("Gemini API error (%s): %s", status_code, message)
            raise GeminiIntegrationError(
                f"Gemini API error ({status_code}): {message}", status_code=status_code
            ) from exc

        except Exception as exc:
            logger.exception("Unexpected error in Gemini generation: %s", exc)
            raise GeminiIntegrationError(f"Unexpected error: {exc}", status_code=500) from exc

    async def check_connection(self) -> bool:
        """Verify Google Gemini API key and connectivity with a shallow models query."""
        if not self.settings.is_gemini_configured or not self._client:
            return False

        try:
            pager = await self._client.aio.models.list(config={"page_size": 1})
            _ = pager
            return True
        except Exception as exc:
            logger.warning("Gemini connection check failed: %s", exc)
            return False
