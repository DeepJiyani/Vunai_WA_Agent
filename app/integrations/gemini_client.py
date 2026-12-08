"""Google Gemini API integration module using the official google-genai SDK."""

import httpx2  # the HTTP library google-genai uses; needed to recognise network errors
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
from app.integrations.base import (
    AIGenerationResult,
    BaseAIClient,
    ChatMessage,
    ChatOptions,
    ReasoningEffort,
    SystemPrompt,
    system_text,
)

logger = get_logger("integrations.gemini")

# Gemini 2.x models take a thinking token budget; Gemini 3+ models take a thinking level.
_THINKING_BUDGETS: dict[ReasoningEffort, int] = {"low": 512, "medium": 2048, "high": 8192}
_THINKING_LEVELS: dict[ReasoningEffort, types.ThinkingLevel] = {
    "low": types.ThinkingLevel.LOW,
    "medium": types.ThinkingLevel.MEDIUM,
    "high": types.ThinkingLevel.HIGH,
}
_GEMINI_ROLES = {"user": "user", "assistant": "model"}


def _thinking_config(model: str, effort: ReasoningEffort | None) -> types.ThinkingConfig | None:
    if effort is None:
        return None
    if model.startswith("gemini-2"):
        return types.ThinkingConfig(thinking_budget=_THINKING_BUDGETS[effort])
    return types.ThinkingConfig(thinking_level=_THINKING_LEVELS[effort])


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
        return await self.generate_chat(
            system=None,
            messages=[ChatMessage(role="user", content=prompt)],
            options=ChatOptions(model=model, temperature=temperature),
        )

    async def generate_chat(
        self,
        system: str | SystemPrompt | None,
        messages: list[ChatMessage],
        options: ChatOptions | None = None,
    ) -> AIGenerationResult:
        """Generate a conversational reply using Gemini generate_content."""
        if not self.settings.is_gemini_configured:
            raise ProviderNotConfiguredError("gemini")

        options = options or ChatOptions()
        target_model = options.model or self.settings.GEMINI_DEFAULT_MODEL
        logger.info("Executing Gemini generation using model: %s", target_model)

        contents = [
            types.Content(role=_GEMINI_ROLES[m.role], parts=[types.Part(text=m.content)])
            for m in messages
        ]
        config = types.GenerateContentConfig(
            system_instruction=system_text(system),
            temperature=options.temperature,
            max_output_tokens=options.max_tokens,
            thinking_config=_thinking_config(target_model, options.reasoning_effort),
        )

        try:
            response = await self.client.aio.models.generate_content(
                model=target_model, contents=contents, config=config
            )
        except errors.APIError as exc:
            raise self._translate_api_error(exc) from exc
        except httpx2.TransportError as exc:  # DNS, connection and timeout failures
            logger.error("Gemini network/timeout error: %s", exc)
            raise GeminiIntegrationError(
                f"Network error communicating with Gemini: {exc}", status_code=504
            ) from exc
        except Exception as exc:
            logger.exception("Unexpected error in Gemini generation: %s", exc)
            raise GeminiIntegrationError(f"Unexpected error: {exc}", status_code=500) from exc

        usage_dict: dict[str, int] | None = None
        usage_meta = getattr(response, "usage_metadata", None)
        if usage_meta:
            usage_dict = {
                "prompt_tokens": getattr(usage_meta, "prompt_token_count", 0) or 0,
                "candidates_tokens": getattr(usage_meta, "candidates_token_count", 0) or 0,
                "total_tokens": getattr(usage_meta, "total_token_count", 0) or 0,
            }

        candidates = getattr(response, "candidates", None)
        finish_reason = getattr(candidates[0], "finish_reason", None) if candidates else None

        return AIGenerationResult(
            text=response.text or "",
            provider="gemini",
            model=target_model,
            usage=usage_dict,
            raw_response={"finish_reason": finish_reason} if finish_reason else None,
        )

    @staticmethod
    def _translate_api_error(exc: errors.APIError) -> Exception:
        """Map a google-genai API error onto the application exception hierarchy."""
        status_code = getattr(exc, "code", 502) or 502
        message = getattr(exc, "message", str(exc))

        if status_code in (401, 403):
            logger.error("Gemini authentication failure: %s", message)
            return AuthenticationError(f"Google Gemini authentication failed: {message}")
        if status_code == 429:
            logger.warning("Gemini rate limit exceeded: %s", message)
            # details carry the quota id, which says whether it is per minute or per day.
            return RateLimitExceededError(
                "gemini",
                f"Google Gemini rate limit reached: {message}",
                details=getattr(exc, "details", None),
            )

        logger.error("Gemini API error (%s): %s", status_code, message)
        return GeminiIntegrationError(
            f"Gemini API error ({status_code}): {message}", status_code=status_code
        )

    async def check_connection(self) -> bool:
        """Verify Google Gemini API key and connectivity with a shallow models query."""
        if not self.settings.is_gemini_configured or not self._client:
            return False

        try:
            await self._client.aio.models.list(config={"page_size": 1})
            return True
        except Exception as exc:
            logger.warning("Gemini connection check failed: %s", exc)
            return False
