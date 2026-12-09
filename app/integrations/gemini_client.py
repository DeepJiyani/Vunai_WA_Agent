"""Google Gemini API integration module using the official google-genai SDK."""

from collections.abc import Sequence
from enum import Enum
from typing import Any

import httpx2  # the HTTP library google-genai uses; needed to recognise network errors
from google import genai
from google.genai import errors, types

from app.core.config import Settings
from app.core.constants import AI_REQUEST_TIMEOUT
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
    EmbedTask,
    ReasoningEffort,
    SystemPrompt,
    Turn,
    chat_only,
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
_EMBED_TASKS: dict[EmbedTask, str] = {"document": "RETRIEVAL_DOCUMENT", "query": "RETRIEVAL_QUERY"}
# Finish reasons that mean a safety filter stopped the reply.
_SAFETY_FINISHES = frozenset(
    {"SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "IMAGE_SAFETY",
     "IMAGE_PROHIBITED_CONTENT", "MODEL_ARMOR"}
)  # fmt: skip
# Finish reasons of a reply that ended normally (or doesn't say).
_COMPLETE_FINISHES = frozenset({"STOP", "FINISH_REASON_UNSPECIFIED"})


def _name(value: object) -> str | None:
    """An SDK enum (or a plain string) as its name, e.g. "MAX_TOKENS"; None otherwise."""
    if isinstance(value, Enum):
        value = value.value
    return value if isinstance(value, str) and value else None


def _count(value: object) -> int:
    return value if isinstance(value, int) else 0


def _usage(response: Any) -> dict[str, int] | None:
    meta = getattr(response, "usage_metadata", None)
    if not meta:
        return None
    return {
        "input_tokens": _count(getattr(meta, "prompt_token_count", 0)),
        "output_tokens": _count(getattr(meta, "candidates_token_count", 0)),
        "thinking_tokens": _count(getattr(meta, "thoughts_token_count", 0)),
        "cached_tokens": _count(getattr(meta, "cached_content_token_count", 0)),
        "total_tokens": _count(getattr(meta, "total_token_count", 0)),
    }


def to_result(response: Any, model: str) -> AIGenerationResult:
    """Map a generate_content response, including a blocked or cut-off one."""
    candidates = getattr(response, "candidates", None)
    finish = _name(getattr(candidates[0], "finish_reason", None)) if candidates else None
    block = _name(getattr(getattr(response, "prompt_feedback", None), "block_reason", None))

    refusal = None
    if block:  # the prompt itself was blocked: no candidates at all
        refusal = block.lower()
    elif finish in _SAFETY_FINISHES:
        refusal = finish.lower()
    cut_off = refusal is None and finish is not None and finish not in _COMPLETE_FINISHES
    if refusal or cut_off:
        logger.warning("Gemini reply unusable (model %s): block=%s finish=%s", model, block, finish)

    return AIGenerationResult(
        text=getattr(response, "text", None) or "",
        provider="gemini",
        model=model,
        usage=_usage(response),
        raw_response={"finish_reason": finish} if finish else None,
        refusal=refusal,
        finish_reason=finish,
        cut_off=cut_off,
    )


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
            self._client = genai.Client(
                api_key=settings.GEMINI_API_KEY,
                # Milliseconds. A timeout is reported as a network error (504).
                http_options=types.HttpOptions(timeout=int(AI_REQUEST_TIMEOUT * 1000)),
            )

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
        messages: Sequence[Turn],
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
            for m in chat_only(messages, "gemini")
        ]
        config = types.GenerateContentConfig(
            system_instruction=system_text(system),
            temperature=options.temperature,
            max_output_tokens=options.max_tokens,
            thinking_config=_thinking_config(target_model, options.reasoning_effort),
            response_mime_type="application/json" if options.json_schema else None,
            response_json_schema=options.json_schema,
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

        return to_result(response, target_model)

    async def embed(
        self,
        texts: Sequence[str],
        *,
        model: str,
        task: EmbedTask,
        dimensions: int | None = None,
    ) -> list[list[float]]:
        """Embed ``texts`` in one request with Gemini embed_content."""
        if not texts:
            return []
        config = types.EmbedContentConfig(
            task_type=_EMBED_TASKS[task], output_dimensionality=dimensions
        )
        try:
            response = await self.client.aio.models.embed_content(
                model=model, contents=list(texts), config=config
            )
        except errors.APIError as exc:
            raise self._translate_api_error(exc) from exc
        except httpx2.TransportError as exc:  # DNS, connection and timeout failures
            logger.error("Gemini network/timeout error: %s", type(exc).__name__)
            raise GeminiIntegrationError(
                f"Network error communicating with Gemini: {exc}", status_code=504
            ) from exc

        vectors = [list(e.values or []) for e in response.embeddings or []]
        if len(vectors) != len(texts) or not all(vectors):
            raise GeminiIntegrationError(
                f"Gemini returned {len(vectors)} embeddings for {len(texts)} texts."
            )
        return vectors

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
