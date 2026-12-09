"""A stand-in model for tests and local runs: no network, no quota.

``LLM_PROVIDER=fake`` makes the bot use it; the settings refuse it in production.
By default it answers every chat with a short text quoting the start of the last
message, so a local dry run shows which messages were answered together. If its
prompt carried notes about the user, the answer lists them too, so the same run
shows what was remembered. A call that asks for JSON gets the smallest answer its
schema allows. Tests queue exact answers, or exceptions to raise, with ``queue``.

Tool runs: ``fake_tool_turn`` is an answer that asks for tools. Its model turn carries
a signature, and a turn that comes back changed is refused, as Gemini refuses one. A
script (``FakeClient(script=...)``, or the file named by ``FAKE_LLM_SCRIPT`` for a real
worker) answers by step: the first answer of a run, then the next one after each tool
turn. It needs no state, so a worker started again after a crash answers the same way.

Its embeddings need no model either: each word of a text adds to one position of
the vector, so texts that share words are close and unrelated texts are not.
"""

import asyncio
import hashlib
import json
import math
import re
import zlib
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.integrations.base import (
    AIGenerationResult,
    BaseAIClient,
    ChatMessage,
    ChatOptions,
    EmbedTask,
    ModelTurn,
    SystemPrompt,
    ToolCall,
    ToolResults,
    Turn,
    system_text,
)

FAKE_MODEL = "fake"
QUOTE_CHARS = 40
MEMORY_HEADING = "WHAT YOU REMEMBER"  # starts the notes about the user in a chat prompt
FAKE_EMBEDDING_DIMENSIONS = 64
FAKE_JSON_TEXT = "Fake text"
# A queued answer: reply text, a full result (to fake a block or a cut-off), or an error.
FakeAnswer = str | AIGenerationResult | Exception

_WORD = re.compile(r"\w+", re.UNICODE)


@dataclass(frozen=True)
class FakeCall:
    """What one generate_chat call was given. ``messages`` are the plain messages;
    ``turns`` also hold the model turns and tool results of a run."""

    system: str | None
    messages: list[ChatMessage]
    options: ChatOptions
    turns: list[Turn]


@dataclass(frozen=True)
class FakeEmbedCall:
    """What one embed call was given."""

    texts: list[str]
    model: str
    task: EmbedTask
    dimensions: int | None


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


def _signature(calls: list[dict[str, Any]], text: str) -> str:
    content = json.dumps({"calls": calls, "text": text}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]


def fake_tool_turn(
    *calls: tuple[str, dict[str, Any]], text: str = "", model: str = FAKE_MODEL
) -> AIGenerationResult:
    """An answer that asks for tools, each given as (name, arguments)."""
    asked = [
        {"id": f"call-{n}", "name": name, "args": args} for n, (name, args) in enumerate(calls)
    ]
    return AIGenerationResult(
        text=text,
        provider="fake",
        model=model,
        usage={"input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0,
               "cached_tokens": 0, "total_tokens": 0},
        finish_reason="STOP",
        tool_calls=tuple(ToolCall(c["id"], c["name"], c["args"]) for c in asked),
        model_turn=ModelTurn(
            "fake", {"calls": asked, "text": text, "signature": _signature(asked, text)}
        ),
    )  # fmt: skip


def check_turn(turn: ModelTurn) -> None:
    """Refuse a model turn that is not exactly as the fake model gave it."""
    data = turn.data
    calls, text = data.get("calls"), data.get("text")
    if (
        turn.provider != "fake"
        or not isinstance(calls, list)
        or not isinstance(text, str)
        or data.get("signature") != _signature(calls, text)
    ):
        raise AssertionError("a model turn came back changed")


def load_script(path: str | Path) -> list[FakeAnswer]:
    """A script file: a JSON list whose items are {"text": ...} or
    {"calls": [{"name": ..., "args": {...}}], "text": ...}."""
    answers: list[FakeAnswer] = []
    for item in json.loads(Path(path).read_text(encoding="utf-8")):
        calls = item.get("calls") or []
        if calls:
            asked = [(call["name"], call.get("args", {})) for call in calls]
            answers.append(fake_tool_turn(*asked, text=item.get("text", "")))
        else:
            answers.append(item["text"])
    return answers


def fake_embedding(text: str, dimensions: int = FAKE_EMBEDDING_DIMENSIONS) -> list[float]:
    """A unit vector built from the words of ``text``; the same text gives the same vector."""
    vector = [0.0] * dimensions
    for word in _WORD.findall(text.lower()):
        vector[zlib.crc32(word.encode("utf-8")) % dimensions] += 1.0
    length = math.sqrt(sum(value * value for value in vector))
    if length == 0:  # no words: any fixed direction, never a zero vector
        return [1.0] + [0.0] * (dimensions - 1)
    return [value / length for value in vector]


def remembered_notes(system: str | None) -> list[str]:
    """The notes about the user that a chat prompt carries, one per listed line."""
    _, _, block = (system or "").partition(MEMORY_HEADING)
    notes: list[str] = []
    for line in block.splitlines():
        if line.startswith("- "):
            notes.append(line[2:].strip())
        elif line.isupper():  # the next heading: the notes are over
            break
    return notes


def smallest_json(schema: dict[str, Any]) -> Any:
    """The smallest value that fits a JSON schema: required fields only, empty lists."""
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if kind == "object":
        properties = schema.get("properties", {})
        return {
            name: smallest_json(properties.get(name, {})) for name in schema.get("required", [])
        }
    if kind == "array":
        return []
    if kind == "string":
        return FAKE_JSON_TEXT
    if kind in ("integer", "number"):
        return schema.get("minimum", 1)
    if kind == "boolean":
        return False
    return None


class FakeClient(BaseAIClient):
    """Answers from a queue, then with a default text; records every call."""

    def __init__(
        self,
        answers: Iterable[FakeAnswer] = (),
        *,
        delay: float = 0.0,
        script: Sequence[FakeAnswer] = (),
    ) -> None:
        self._answers: deque[FakeAnswer] = deque(answers)
        self.script = list(script)  # answers by step of a run, after the queue is empty
        self.delay = delay  # seconds each call takes, to test what happens meanwhile
        self.calls: list[FakeCall] = []
        self.embed_calls: list[FakeEmbedCall] = []
        self.embed_error: Exception | None = None  # set it to make embed calls fail
        self.embed_delay = 0.0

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
        messages: Sequence[Turn],
        options: ChatOptions | None = None,
    ) -> AIGenerationResult:
        options = options or ChatOptions()
        chat = [turn for turn in messages if isinstance(turn, ChatMessage)]
        self.calls.append(FakeCall(system_text(system), chat, options, list(messages)))
        steps = [turn for turn in messages if isinstance(turn, ModelTurn)]
        for turn in steps:
            check_turn(turn)
        if self.delay:
            await asyncio.sleep(self.delay)

        if self._answers:
            answer = self._answers.popleft()
        elif self.script:
            answer = self.script[min(len(steps), len(self.script) - 1)]
        else:
            answer = self._default(system_text(system), chat, options)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, AIGenerationResult):
            return answer
        input_chars = len(system_text(system) or "") + sum(_chars(turn) for turn in messages)
        return fake_result(answer, model=options.model or FAKE_MODEL, input_chars=input_chars)

    def _default(
        self, system: str | None, messages: list[ChatMessage], options: ChatOptions
    ) -> str:
        if options.json_schema is not None:
            return json.dumps(smallest_json(options.json_schema), ensure_ascii=False)
        last = messages[-1].content if messages else ""
        quote = last if len(last) <= QUOTE_CHARS else f"{last[:QUOTE_CHARS]}…"
        notes = remembered_notes(system)
        remembers = f" (remembers: {'; '.join(notes)})" if notes else ""
        return f"Fake reply {len(self.calls)} to: {quote}{remembers}"

    async def embed(
        self,
        texts: Sequence[str],
        *,
        model: str,
        task: EmbedTask,
        dimensions: int | None = None,
    ) -> list[list[float]]:
        self.embed_calls.append(FakeEmbedCall(list(texts), model, task, dimensions))
        if self.embed_delay:
            await asyncio.sleep(self.embed_delay)
        if self.embed_error is not None:
            raise self.embed_error
        size = dimensions or FAKE_EMBEDDING_DIMENSIONS
        return [fake_embedding(text, size) for text in texts]

    async def check_connection(self) -> bool:
        return True


def _chars(turn: Turn) -> int:
    if isinstance(turn, ChatMessage):
        return len(turn.content)
    if isinstance(turn, ToolResults):
        return sum(len(json.dumps(r.payload, ensure_ascii=False)) for r in turn.results)
    return len(json.dumps(turn.data, ensure_ascii=False))
