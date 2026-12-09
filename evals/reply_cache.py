"""A saved-answer cache for eval reruns: the same request is answered without a call.

The key is a hash of everything the model is sent: the system prompt (so the prompt
version and the date shown), every turn of the conversation, the tool declarations and
the options, model included. A changed prompt, message or setting misses; an unchanged
one is answered from ``evals/cache``. Only usable answers are kept; errors never are.

Use it for reruns of evals whose code did not change (``--cache``). A gate run of
changed code runs without it, so every answer is fresh.
"""

import hashlib
import json
from collections.abc import Sequence
from dataclasses import asdict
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
    Turn,
)

CACHE_DIR = Path(__file__).parent / "cache"


def _turn(turn: Turn) -> dict[str, Any]:
    if isinstance(turn, ChatMessage):
        return {"message": [turn.role, turn.content]}
    if isinstance(turn, ModelTurn):
        return {"model_turn": [turn.provider, turn.data]}
    return {"results": [[r.call_id, r.name, r.payload] for r in turn.results]}


def request_key(
    system: str | SystemPrompt | None, messages: Sequence[Turn], options: ChatOptions
) -> str:
    """The hash of one request: equal requests, equal keys."""
    if isinstance(system, SystemPrompt):
        system_part: Any = [system.fixed, system.per_turn]
    else:
        system_part = system
    request = {
        "system": system_part,
        "messages": [_turn(turn) for turn in messages],
        "options": asdict(options),
    }
    content = json.dumps(request, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _to_json(result: AIGenerationResult) -> dict[str, Any]:
    data = asdict(result)
    data["raw_response"] = None  # not needed again, and may be large
    return data


def _from_json(data: dict[str, Any]) -> AIGenerationResult:
    calls = tuple(ToolCall(**call) for call in data.pop("tool_calls", ()))
    turn = data.pop("model_turn", None)
    return AIGenerationResult(
        **data, tool_calls=calls, model_turn=ModelTurn(**turn) if turn else None
    )


class CachedClient(BaseAIClient):
    """Answers a request it has seen from the cache, and every other one from ``inner``."""

    def __init__(self, inner: BaseAIClient, directory: Path = CACHE_DIR) -> None:
        self.inner = inner
        self.directory = directory
        self.hits = 0
        self.misses = 0

    async def generate_text(
        self, prompt: str, model: str | None = None, temperature: float | None = None
    ) -> AIGenerationResult:
        return await self.inner.generate_text(prompt, model, temperature)

    async def generate_chat(
        self,
        system: str | SystemPrompt | None,
        messages: Sequence[Turn],
        options: ChatOptions | None = None,
    ) -> AIGenerationResult:
        options = options or ChatOptions()
        path = self.directory / f"{request_key(system, messages, options)}.json"
        if path.is_file():
            self.hits += 1
            return _from_json(json.loads(path.read_text(encoding="utf-8")))
        self.misses += 1
        result = await self.inner.generate_chat(system, messages, options)
        if result.problem is None:
            self.directory.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(_to_json(result), ensure_ascii=False), encoding="utf-8")
        return result

    async def embed(
        self,
        texts: Sequence[str],
        *,
        model: str,
        task: EmbedTask,
        dimensions: int | None = None,
    ) -> list[list[float]]:
        return await self.inner.embed(texts, model=model, task=task, dimensions=dimensions)

    async def check_connection(self) -> bool:
        return await self.inner.check_connection()
