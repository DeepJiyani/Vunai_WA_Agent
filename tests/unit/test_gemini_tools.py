"""Tool calls with Gemini, on the SDK's own types (U2)."""

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from google.genai import types

from app.core.config import Settings
from app.integrations.base import (
    ChatMessage,
    ChatOptions,
    Image,
    ModelTurn,
    ToolResult,
    ToolResults,
    ToolSpec,
)
from app.integrations.gemini_client import GeminiClient, to_contents, to_result

MODEL = "gemini-3.5-flash-lite"
ASK = ChatMessage("user", "yaad rakhjo, hu Surat ma rahu chhu ane ketla vagya?")
REMEMBER = ToolSpec(
    name="remember",
    description="Store a lasting fact about the user.",
    parameters={"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
)
SIGNATURE = b"\x00signed\xffreasoning"


def asking_response(*, with_ids: bool = True) -> types.GenerateContentResponse:
    parts = [
        types.Part(text="I should save this.", thought=True),
        types.Part(
            function_call=types.FunctionCall(
                id="fc-1" if with_ids else None, name="remember", args={"text": "Lives in Surat"}
            ),
            thought_signature=SIGNATURE,
        ),
        types.Part(
            function_call=types.FunctionCall(
                id="fc-2" if with_ids else None, name="current_time", args={}
            )
        ),
    ]
    return types.GenerateContentResponse(
        candidates=[
            types.Candidate(
                content=types.Content(role="model", parts=parts),
                finish_reason=types.FinishReason.STOP,
            )
        ]
    )


def test_tool_calls_are_read_in_order_and_the_turn_is_kept() -> None:
    result = to_result(asking_response(), MODEL)

    assert [(c.id, c.name, c.args) for c in result.tool_calls] == [
        ("fc-1", "remember", {"text": "Lives in Surat"}),
        ("fc-2", "current_time", {}),
    ]
    assert result.text == "" and result.problem is None  # the thought is not the reply
    assert result.model_turn is not None and result.model_turn.provider == "gemini"


def test_calls_without_ids_get_ids_by_position() -> None:
    result = to_result(asking_response(with_ids=False), MODEL)
    assert [c.id for c in result.tool_calls] == ["call-0", "call-1"]


def test_the_turn_survives_json_and_goes_back_unchanged() -> None:
    response = asking_response()
    result = to_result(response, MODEL)
    assert result.model_turn is not None

    stored = json.loads(json.dumps(result.model_turn.data))  # as the journal keeps it
    contents = to_contents([ASK, ModelTurn("gemini", stored)])

    original = response.candidates[0].content  # type: ignore[index]
    assert contents[1] == original
    assert contents[1].parts[1].thought_signature == SIGNATURE  # type: ignore[index]


def turn_of(result: Any) -> ModelTurn:
    assert result.model_turn is not None
    return result.model_turn


def results(result: Any) -> ToolResults:
    return ToolResults(
        tuple(
            ToolResult(c.id, c.name, {"ok": True, "n": n}) for n, c in enumerate(result.tool_calls)
        )
    )


def test_tool_results_answer_the_calls_in_order() -> None:
    result = to_result(asking_response(), MODEL)
    contents = to_contents([ASK, turn_of(result), results(result)])

    answer = contents[2]
    assert answer.role == "user"
    responses = [part.function_response for part in answer.parts or []]
    assert [(r.id, r.name, r.response) for r in responses if r] == [
        ("fc-1", "remember", {"ok": True, "n": 0}),
        ("fc-2", "current_time", {"ok": True, "n": 1}),
    ]


def test_made_up_ids_are_not_sent_back() -> None:
    result = to_result(asking_response(with_ids=False), MODEL)
    contents = to_contents([ASK, turn_of(result), results(result)])
    assert [p.function_response.id for p in contents[2].parts or [] if p.function_response] == [
        None,
        None,
    ]


def test_a_turn_of_another_provider_is_refused() -> None:
    with pytest.raises(ValueError, match="fake model turn"):
        to_contents([ASK, ModelTurn("fake", {"calls": []})])


def test_a_picture_goes_after_the_text_as_inline_data() -> None:
    shot = Image(data=b"\xff\xd8jpeg", mime_type="image/jpeg")
    [content] = to_contents([ChatMessage(role="user", content="The page", images=(shot,))])
    parts = content.parts or []
    assert parts[0].text == "The page"
    assert parts[1].inline_data is not None
    assert parts[1].inline_data.data == b"\xff\xd8jpeg"
    assert parts[1].inline_data.mime_type == "image/jpeg"


def test_a_picture_never_shows_its_bytes() -> None:
    assert repr(Image(data=b"secret-bytes", mime_type="image/png")) == "Image(image/png, 12 bytes)"


async def generate(settings: Settings, options: ChatOptions) -> types.GenerateContentConfig:
    client = GeminiClient(settings)
    with patch.object(client.client.aio.models, "generate_content", new_callable=AsyncMock) as gen:
        gen.return_value = asking_response()
        await client.generate_chat("SYSTEM", [ASK], options)
    assert gen.await_args is not None
    return gen.await_args.kwargs["config"]


async def test_tools_are_declared_and_never_run_by_the_sdk(mock_settings: Settings) -> None:
    config = await generate(mock_settings, ChatOptions(model=MODEL, tools=(REMEMBER,)))

    assert config.tools is not None
    declaration = config.tools[0].function_declarations[0]  # type: ignore[index]
    assert declaration.name == "remember"
    assert declaration.parameters_json_schema == REMEMBER.parameters
    assert config.automatic_function_calling is not None
    assert config.automatic_function_calling.disable is True
    assert config.tool_config is None  # the model chooses


async def test_tool_choice_none_makes_the_model_write(mock_settings: Settings) -> None:
    options = ChatOptions(model=MODEL, tools=(REMEMBER,), tool_choice="none")
    config = await generate(mock_settings, options)
    assert config.tool_config is not None
    calling = config.tool_config.function_calling_config
    assert calling is not None and calling.mode == types.FunctionCallingConfigMode.NONE


async def test_a_call_without_tools_declares_none(mock_settings: Settings) -> None:
    config = await generate(mock_settings, ChatOptions(model=MODEL))
    assert config.tools is None and config.automatic_function_calling is None
