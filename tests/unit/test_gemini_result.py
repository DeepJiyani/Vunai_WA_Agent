"""Mapping Gemini responses (built with the SDK's own types) onto AIGenerationResult (U5)."""

from unittest.mock import patch

from google.genai import types

from app.core.config import Settings
from app.core.constants import AI_REQUEST_TIMEOUT
from app.integrations.gemini_client import GeminiClient, to_result

MODEL = "gemini-3.5-flash-lite"


def candidate(finish: str, *parts: types.Part) -> types.Candidate:
    content = types.Content(role="model", parts=list(parts)) if parts else None
    return types.Candidate(content=content, finish_reason=types.FinishReason(finish))


def test_a_normal_reply_with_full_usage() -> None:
    thought, answer = types.Part(text="plan", thought=True), types.Part(text="Hi")
    response = types.GenerateContentResponse(
        candidates=[candidate("STOP", thought, answer)],
        usage_metadata=types.GenerateContentResponseUsageMetadata(
            prompt_token_count=1200,
            candidates_token_count=12,
            thoughts_token_count=40,
            cached_content_token_count=1000,
            total_token_count=1252,
        ),
    )
    result = to_result(response, MODEL)

    assert result.text == "Hi"  # thought parts are never part of the reply
    assert result.finish_reason == "STOP"
    assert result.refusal is None and not result.cut_off
    assert result.usage == {
        "input_tokens": 1200,
        "output_tokens": 12,
        "thinking_tokens": 40,
        "cached_tokens": 1000,
        "total_tokens": 1252,
    }


def test_a_reply_stopped_by_the_token_limit_is_cut_off() -> None:
    response = types.GenerateContentResponse(
        candidates=[candidate("MAX_TOKENS", types.Part(text="Kal savare"))]
    )
    result = to_result(response, MODEL)
    assert result.text == "Kal savare"
    assert result.finish_reason == "MAX_TOKENS"
    assert result.cut_off and result.refusal is None


def test_a_blocked_prompt_is_a_refusal() -> None:
    response = types.GenerateContentResponse(
        prompt_feedback=types.GenerateContentResponsePromptFeedback(
            block_reason=types.BlockedReason.PROHIBITED_CONTENT
        )
    )
    result = to_result(response, MODEL)
    assert result.text == ""
    assert result.refusal == "prohibited_content"
    assert result.finish_reason is None and not result.cut_off
    assert result.usage is None


def test_a_reply_stopped_by_a_safety_filter_is_a_refusal() -> None:
    result = to_result(types.GenerateContentResponse(candidates=[candidate("SAFETY")]), MODEL)
    assert result.refusal == "safety"
    assert not result.cut_off


def test_other_early_stops_count_as_cut_off() -> None:
    response = types.GenerateContentResponse(
        candidates=[candidate("RECITATION", types.Part(text="x"))]
    )
    assert to_result(response, MODEL).cut_off


def test_requests_have_a_timeout(mock_settings: Settings) -> None:
    with patch("app.integrations.gemini_client.genai.Client") as client_class:
        GeminiClient(mock_settings)
    http_options = client_class.call_args.kwargs["http_options"]
    assert http_options.timeout == int(AI_REQUEST_TIMEOUT * 1000)
