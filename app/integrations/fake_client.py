"""A stand-in model for tests and local runs: no network, no quota.

``LLM_PROVIDER=fake`` makes the bot use it; the settings refuse it in production.
By default it answers every chat with a short text quoting the start of the last
message, so a local dry run shows which messages were answered together. Tests
queue exact answers, or exceptions to raise, with ``queue``.
"""

import asyncio
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass

from app.integrations.base import (
    AIGenerationResult,
    BaseAIClient,
    ChatMessage,
    ChatOptions,
    SystemPrompt,
    system_text,
)

FAKE_MODEL = "fake"
QUOTE_CHARS = 40
# A queued answer: reply text, a full result (to fake a block or a cut-off), or an error.
FakeAnswer = str | AIGenerationResult | Exception


@dataclass(frozen=True)
class FakeCall:
    """What one generate_chat call was given."""

    system: str | None
    messages: list[ChatMessage]
    options: ChatOptions


def fake_result(text: str, *, model: str = FAKE_MODEL, input_chars: int = 0) -> AIGenerationResult:
    """A normal, complete answer with rough token counts (4 characters a token)."""
    input_tokens, output_tokens = input_chars // 4, len(text) // 4
    return AIGenerationResult(
        text=text,
        provider="fake",
        model=model,
        usage={
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "thinking_tokens": 0,
            "cached_tokens": 0,
            "total_tokens": input_tokens + output_tokens,
        },
        finish_reason="STOP",
    )


class FakeClient(BaseAIClient):
    """Answers from a queue, then with a default text; records every call."""

    def __init__(self, answers: Iterable[FakeAnswer] = (), *, delay: float = 0.0) -> None:
        self._answers: deque[FakeAnswer] = deque(answers)
        self.delay = delay  # seconds each call takes, to test what happens meanwhile
        self.calls: list[FakeCall] = []

    def queue(self, *answers: FakeAnswer) -> None:
        self._answers.extend(answers)

    async def generate_text(
        self, prompt: str, model: str | None = None, temperature: float | None = None
    ) -> AIGenerationResult:
        options = ChatOptions(model=model, temperature=temperature)
        return await self.generate_chat(None, [ChatMessage(role="user", content=prompt)], options)

    async def generate_chat(
        self,
        system: str | SystemPrompt | None,
        messages: list[ChatMessage],
        options: ChatOptions | None = None,
    ) -> AIGenerationResult:
        options = options or ChatOptions()
        self.calls.append(FakeCall(system_text(system), list(messages), options))
        if self.delay:
            await asyncio.sleep(self.delay)

        answer = self._answers.popleft() if self._answers else self._default_text(messages)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, AIGenerationResult):
            return answer
        input_chars = len(system_text(system) or "") + sum(len(m.content) for m in messages)
        return fake_result(answer, model=options.model or FAKE_MODEL, input_chars=input_chars)

    def _default_text(self, messages: list[ChatMessage]) -> str:
        last = messages[-1].content if messages else ""
        quote = last if len(last) <= QUOTE_CHARS else f"{last[:QUOTE_CHARS]}…"
        return f"Fake reply {len(self.calls)} to: {quote}"

    async def check_connection(self) -> bool:
        return True
