"""U8: the reply cache of the evals."""

from pathlib import Path

from app.integrations.base import (
    AIGenerationResult,
    ChatMessage,
    ChatOptions,
    SystemPrompt,
    ToolResult,
    ToolResults,
    ToolSpec,
)
from app.integrations.fake_client import FakeClient, check_turn, fake_tool_turn
from evals.reply_cache import CachedClient, request_key

SYSTEM = SystemPrompt(fixed="You are kind.", per_turn="It is Monday.")
HISTORY = [ChatMessage("user", "kem cho")]
OPTIONS = ChatOptions(model="m", temperature=0.5)


async def test_the_same_request_is_answered_without_a_call(tmp_path: Path) -> None:
    inner = FakeClient(["Majama!", "Another answer"])
    cache = CachedClient(inner, tmp_path)

    first = await cache.generate_chat(SYSTEM, HISTORY, OPTIONS)
    again = await cache.generate_chat(SYSTEM, HISTORY, OPTIONS)

    assert first.text == again.text == "Majama!"
    assert len(inner.calls) == 1
    assert (cache.hits, cache.misses) == (1, 1)
    assert again.usage == first.usage and again.finish_reason == "STOP"


async def test_a_changed_prompt_message_or_setting_misses(tmp_path: Path) -> None:
    inner = FakeClient(["one", "two", "three", "four"])
    cache = CachedClient(inner, tmp_path)
    await cache.generate_chat(SYSTEM, HISTORY, OPTIONS)
    await cache.generate_chat(SystemPrompt("You are kind!", "It is Monday."), HISTORY, OPTIONS)
    await cache.generate_chat(SYSTEM, [ChatMessage("user", "kem cho?")], OPTIONS)
    await cache.generate_chat(SYSTEM, HISTORY, ChatOptions(model="other", temperature=0.5))
    assert len(inner.calls) == 4 and cache.hits == 0


async def test_an_unusable_answer_is_not_kept(tmp_path: Path) -> None:
    blocked = AIGenerationResult(text="", provider="fake", model="m", refusal="unspecified")
    inner = FakeClient([blocked, "Now it works"])
    cache = CachedClient(inner, tmp_path)
    assert (await cache.generate_chat(SYSTEM, HISTORY, OPTIONS)).refusal == "unspecified"
    assert (await cache.generate_chat(SYSTEM, HISTORY, OPTIONS)).text == "Now it works"
    assert len(inner.calls) == 2


async def test_a_tool_turn_comes_back_whole(tmp_path: Path) -> None:
    spec = ToolSpec("current_time", "The time.", {"type": "object", "properties": {}})
    options = ChatOptions(model="m", tools=(spec,))
    inner = FakeClient([fake_tool_turn(("current_time", {}), text="checking")])
    cache = CachedClient(inner, tmp_path)

    fresh = await cache.generate_chat(SYSTEM, HISTORY, options)
    saved = await cache.generate_chat(SYSTEM, HISTORY, options)

    assert saved.tool_calls == fresh.tool_calls
    assert saved.model_turn == fresh.model_turn and saved.model_turn is not None
    check_turn(saved.model_turn)  # unchanged, so the model accepts it back
    results = ToolResults((ToolResult("call-0", "current_time", {"output": {"time": "9:05"}}),))
    turns = [*HISTORY, saved.model_turn, results]
    assert request_key(SYSTEM, turns, options) != request_key(SYSTEM, HISTORY, options)
