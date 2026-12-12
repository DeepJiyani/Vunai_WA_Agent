"""Tool calls in the model interface and in the fake model (U1)."""

import json
from pathlib import Path

import pytest

from app.core.config import Settings
from app.integrations.base import (
    AIGenerationResult,
    ChatMessage,
    ChatOptions,
    Image,
    ModelTurn,
    ToolResult,
    ToolResults,
    chat_only,
)
from app.integrations.fake_client import FakeClient, fake_tool_turn, load_script
from app.integrations.llm_limiter import outcome
from app.worker_main import model_client

HELLO = ChatMessage("user", "yaad rakhna, hu Surat ma rahu chhu")


def result(**fields: object) -> AIGenerationResult:
    return AIGenerationResult(provider="gemini", model="m", **fields)  # type: ignore[arg-type]


def test_an_answer_that_asks_for_tools_needs_no_text() -> None:
    asking = fake_tool_turn(("remember", {"text": "Lives in Surat"}))
    assert asking.text == "" and asking.problem is None
    assert outcome(asking, None) == ("ok", None)
    assert result(text="").problem == "empty"
    assert result(text="", refusal="safety").problem == "blocked"


def test_a_tool_turn_names_its_calls_in_order() -> None:
    asking = fake_tool_turn(("list_known", {}), ("current_time", {}), text="ek minute")
    assert [(c.id, c.name, c.args) for c in asking.tool_calls] == [
        ("call-0", "list_known", {}),
        ("call-1", "current_time", {}),
    ]
    assert asking.model_turn is not None and asking.text == "ek minute"


def results_for(asking: AIGenerationResult) -> ToolResults:
    return ToolResults(tuple(ToolResult(c.id, c.name, {"ok": True}) for c in asking.tool_calls))


async def test_the_fake_model_takes_its_turn_back_unchanged() -> None:
    asking = fake_tool_turn(("remember", {"text": "Lives in Surat"}))
    model = FakeClient([asking, "Yaad rakhyu!"])
    assert asking.model_turn is not None
    first = await model.generate_chat(None, [HELLO])
    second = await model.generate_chat(None, [HELLO, asking.model_turn, results_for(asking)])

    assert first is asking and second.text == "Yaad rakhyu!"
    assert model.calls[1].messages == [HELLO]  # plain messages only
    assert len(model.calls[1].turns) == 3


async def test_a_changed_turn_is_refused() -> None:
    asking = fake_tool_turn(("remember", {"text": "Lives in Surat"}))
    assert asking.model_turn is not None
    changed = dict(asking.model_turn.data)
    changed["calls"] = [{"id": "call-0", "name": "forget", "args": {"ids": [1]}}]
    with pytest.raises(AssertionError, match="changed"):
        await FakeClient().generate_chat(None, [HELLO, ModelTurn("fake", changed)])


async def test_a_script_answers_by_step_and_needs_no_state() -> None:
    asking = fake_tool_turn(("remember", {"text": "Lives in Surat"}))
    script = [asking, "Yaad rakhyu!"]
    assert asking.model_turn is not None
    after_tools = [HELLO, asking.model_turn, results_for(asking)]

    first = FakeClient(script=script)
    assert (await first.generate_chat(None, [HELLO])).tool_calls == asking.tool_calls
    # A new model, as after a crash, gives the step's answer at once.
    again = FakeClient(script=script)
    assert (await again.generate_chat(None, after_tools)).text == "Yaad rakhyu!"
    # Later runs start the script again; extra steps repeat the last answer.
    assert (await again.generate_chat(None, [HELLO])).tool_calls == asking.tool_calls


def test_a_script_file_is_loaded(tmp_path: Path) -> None:
    path = tmp_path / "script.json"
    steps = [
        {"calls": [{"name": "remember", "args": {"text": "Lives in Surat"}}]},
        {"text": "Yaad rakhyu!"},
    ]
    path.write_text(json.dumps(steps), encoding="utf-8")

    answers = load_script(path)
    assert isinstance(answers[0], AIGenerationResult)
    assert [c.name for c in answers[0].tool_calls] == ["remember"]
    assert answers[1] == "Yaad rakhyu!"


def test_the_worker_uses_the_script_file(tmp_path: Path) -> None:
    path = tmp_path / "script.json"
    path.write_text(json.dumps([{"text": "scripted"}]), encoding="utf-8")
    settings = Settings(_env_file=None, LLM_PROVIDER="fake", FAKE_LLM_SCRIPT=str(path))  # type: ignore[call-arg]
    client = model_client(settings)
    assert isinstance(client, FakeClient) and client.script == ["scripted"]


def test_providers_without_tools_refuse_a_tool_turn() -> None:
    asking = fake_tool_turn(("current_time", {}))
    assert asking.model_turn is not None
    assert chat_only([HELLO], "claude") == [HELLO]
    with pytest.raises(ValueError, match="claude has no tool calling"):
        chat_only([HELLO, asking.model_turn], "claude")


def test_providers_without_images_refuse_a_picture() -> None:
    shot = ChatMessage(role="user", content="look", images=(Image(b"x", "image/png"),))
    with pytest.raises(ValueError, match="openai has no image input"):
        chat_only([shot], "openai")


def test_tools_are_options() -> None:
    assert ChatOptions().tools is None and ChatOptions().tool_choice == "auto"
