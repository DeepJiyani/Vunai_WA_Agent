"""Base interface and common result structures for AI integrations."""

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

ChatRole = Literal["user", "assistant"]
ReasoningEffort = Literal["low", "medium", "high"]
# What an embedding is for: a stored text to be found later, or the text to search with.
EmbedTask = Literal["document", "query"]
# "none" makes the model answer in text even though tools are declared.
ToolChoice = Literal["auto", "none"]


@dataclass(frozen=True)
class ToolSpec:
    """A tool the model may ask for: its name, what it does, and a JSON schema of its
    arguments."""

    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True)
class ToolCall:
    """The model asks for one tool. ``id`` is the provider's, or made up when it has none."""

    id: str
    name: str
    args: dict[str, Any]


@dataclass(frozen=True)
class ModelTurn:
    """The model's answer as the provider gave it, JSON-safe and opaque.

    Within one run it goes back to the provider unchanged: Gemini signs its reasoning
    there, and a changed turn is refused.
    """

    provider: str
    data: dict[str, Any]


@dataclass(frozen=True)
class ToolResult:
    """What one tool call returned, for the model."""

    call_id: str
    name: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class ToolResults:
    """The results of every call of one model turn, in the order they were asked for."""

    results: tuple[ToolResult, ...]


@dataclass(frozen=True)
class AIGenerationResult:
    """Standardized output produced by any AI client implementation."""

    text: str
    provider: str
    model: str
    # Token counts. Gemini and the fake model use the names in USAGE_KEYS.
    usage: dict[str, int] | None = None
    raw_response: dict[str, Any] | None = None
    # Set when the provider's safety system declined to answer: the category if the
    # provider names one (e.g. "reasoning_extraction"), otherwise "unspecified".
    refusal: str | None = None
    # Why the model stopped, in the provider's own words (e.g. "STOP", "MAX_TOKENS").
    finish_reason: str | None = None
    # The model stopped before finishing its reply (token limit or another early stop).
    cut_off: bool = False
    # The tools the model asks for; empty when it answered in text.
    tool_calls: tuple[ToolCall, ...] = ()
    # The answer as the provider gave it, set when it must go back within a run.
    model_turn: ModelTurn | None = None

    @property
    def problem(self) -> "AnswerProblem | None":
        """Why this answer can't be used, or None if it can. An answer that asks for
        tools needs no text."""
        if self.refusal is not None:
            return "blocked"
        if self.cut_off:
            return "cut_off"
        if not self.tool_calls and not self.text.strip():
            return "empty"
        return None


# "wrong_script", "reasoning" (the model's notes about the user instead of a reply) and
# "tool_text" (a tool call written out as text) are found after the call, by the reply
# code (app/bot/reply.py).
AnswerProblem = Literal["blocked", "cut_off", "empty", "wrong_script", "reasoning", "tool_text"]


# Usage names: tokens in the prompt (cached ones included), in the reply, spent on
# thinking, served from the prompt cache, and all of them together.
USAGE_KEYS = ("input_tokens", "output_tokens", "thinking_tokens", "cached_tokens", "total_tokens")


@dataclass(frozen=True)
class Image:
    """A picture sent with a message, such as a browser screenshot (Phase 8)."""

    data: bytes
    mime_type: Literal["image/jpeg", "image/png"]

    def __repr__(self) -> str:  # never dump the bytes into a log
        return f"Image({self.mime_type}, {len(self.data)} bytes)"


@dataclass(frozen=True)
class ChatMessage:
    """One turn of a conversation, in provider-neutral form. Only Gemini and the fake
    model take ``images``."""

    role: ChatRole
    content: str
    images: tuple[Image, ...] = ()


# One item of a conversation: a message, or within a run the model's own turn and the
# results of the tools it asked for.
Turn = ChatMessage | ModelTurn | ToolResults


def chat_only(turns: Sequence[Turn], provider: str) -> list[ChatMessage]:
    """The turns as plain messages, for a provider that has no tools or images here.

    Raises:
        ValueError: a turn of a tool run, or a picture, is among them.
    """
    messages = [turn for turn in turns if isinstance(turn, ChatMessage)]
    if len(messages) != len(turns):
        raise ValueError(f"{provider} has no tool calling here")
    if any(m.images for m in messages):
        raise ValueError(f"{provider} has no image input here")
    return messages


@dataclass(frozen=True)
class SystemPrompt:
    """A system prompt split into a part that never changes and a per-turn part.

    Sending the fixed part first, unchanged, lets providers reuse it from their
    prompt cache, which bills it at a fraction of the normal input price.
    """

    fixed: str
    per_turn: str = ""

    @property
    def text(self) -> str:
        return "\n\n".join(part for part in (self.fixed, self.per_turn) if part)


def system_text(system: "str | SystemPrompt | None") -> str | None:
    """The system prompt as one string, for providers that cache prefixes on their own."""
    return system.text if isinstance(system, SystemPrompt) else system


@dataclass(frozen=True)
class ChatOptions:
    """Provider-neutral generation options.

    Every field is optional; ``None`` means "use the provider default".
    Clients silently skip options their API or model does not support.
    """

    model: str | None = None
    max_tokens: int | None = None
    temperature: float | None = None
    reasoning_effort: ReasoningEffort | None = None
    # A JSON schema: the reply must be JSON that matches it. The caller still parses
    # and checks the reply; this only makes the model answer in that shape.
    json_schema: dict[str, Any] | None = None
    # Tools the model may ask for. The provider never runs them itself.
    tools: tuple[ToolSpec, ...] | None = None
    tool_choice: ToolChoice = "auto"


class BaseAIClient(ABC):
    """Minimal abstract base class for independent AI provider clients."""

    @abstractmethod
    async def generate_text(
        self,
        prompt: str,
        model: str | None = None,
        temperature: float | None = None,
    ) -> AIGenerationResult:
        """Generate text asynchronously using the configured or explicitly specified model.

        Args:
            prompt: User prompt or instruction.
            model: Optional model identifier override.
            temperature: Optional sampling temperature.

        Returns:
            AIGenerationResult with normalized output and metadata.

        Raises:
            AppException / IntegrationError subclass on communication failure.
        """
        pass

    async def generate_chat(
        self,
        system: str | SystemPrompt | None,
        messages: Sequence[Turn],
        options: ChatOptions | None = None,
    ) -> AIGenerationResult:
        """Generate the next assistant reply for a multi-turn conversation.

        Args:
            system: System prompt (instructions), or None for no system prompt.
                A ``SystemPrompt`` keeps its fixed part cacheable.
            messages: Conversation so far, oldest first, ending with a user turn, or
                within a tool run with the results of the model's last tool calls.
            options: Optional generation options.

        Raises:
            NotImplementedError: If the provider does not support chat yet.
        """
        raise NotImplementedError(f"{type(self).__name__} does not support chat yet.")

    async def embed(
        self,
        texts: Sequence[str],
        *,
        model: str,
        task: EmbedTask,
        dimensions: int | None = None,
    ) -> list[list[float]]:
        """One embedding per text, in the same order.

        Args:
            task: "document" for texts that are stored, "query" for the text searched with.
            dimensions: Size of each embedding; None for the model's own size.

        Raises:
            NotImplementedError: If the provider has no embeddings here.
        """
        raise NotImplementedError(f"{type(self).__name__} does not support embeddings.")

    @abstractmethod
    async def check_connection(self) -> bool:
        """Perform a lightweight, non-blocking check to verify API connectivity and credentials.

        Returns:
            bool: True if connection check succeeds, False otherwise.
        """
        pass
