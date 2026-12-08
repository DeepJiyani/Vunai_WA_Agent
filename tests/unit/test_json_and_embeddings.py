"""JSON output and embeddings: the Gemini requests (U9) and the fake model (U10)."""

import json
import math
from collections.abc import Mapping
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx2
import pytest
from google.genai import types

from app.core.config import Settings
from app.core.exceptions import GeminiIntegrationError
from app.integrations.base import ChatMessage, ChatOptions
from app.integrations.fake_client import (
    FAKE_EMBEDDING_DIMENSIONS,
    FAKE_JSON_TEXT,
    FakeClient,
    fake_embedding,
    smallest_json,
)
from app.integrations.gemini_client import GeminiClient
from app.integrations.openrouter_client import OpenRouterClient

ASK = [ChatMessage(role="user", content="Summarise this.")]
SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "facts": {"type": "array", "items": {"type": "string"}},
        "importance": {"type": "integer", "minimum": 1, "maximum": 5},
        "kind": {"type": "string", "enum": ["profile", "fact"]},
        "note": {"type": "string"},
    },
    "required": ["summary", "facts", "importance", "kind"],
}


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))  # both are unit vectors


def embeddings(*vectors: list[float]) -> types.EmbedContentResponse:
    return types.EmbedContentResponse(
        embeddings=[types.ContentEmbedding(values=vector) for vector in vectors]
    )


def sent(mock: AsyncMock) -> Mapping[str, Any]:
    """The keyword arguments of the mocked SDK call."""
    assert mock.await_args is not None
    return mock.await_args.kwargs


# --- Gemini requests ---------------------------------------------------------------


async def test_gemini_json_request_carries_the_schema(mock_settings: Settings) -> None:
    client = GeminiClient(mock_settings)
    response = MagicMock(text='{"summary": "x"}', candidates=[], usage_metadata=None)
    with patch.object(client.client.aio.models, "generate_content", new_callable=AsyncMock) as gen:
        gen.return_value = response
        result = await client.generate_chat(None, ASK, ChatOptions(json_schema=SCHEMA))

    config = sent(gen)["config"]
    assert config.response_mime_type == "application/json"
    assert config.response_json_schema == SCHEMA
    assert json.loads(result.text) == {"summary": "x"}


async def test_gemini_chat_request_asks_for_no_json(mock_settings: Settings) -> None:
    client = GeminiClient(mock_settings)
    response = MagicMock(text="Majama", candidates=[], usage_metadata=None)
    with patch.object(client.client.aio.models, "generate_content", new_callable=AsyncMock) as gen:
        gen.return_value = response
        await client.generate_chat(None, ASK, ChatOptions())

    config = sent(gen)["config"]
    assert config.response_mime_type is None and config.response_json_schema is None


async def test_gemini_embedding_request_carries_size_and_task(mock_settings: Settings) -> None:
    client = GeminiClient(mock_settings)
    with patch.object(client.client.aio.models, "embed_content", new_callable=AsyncMock) as embed:
        embed.return_value = embeddings([0.1, 0.2], [0.3, 0.4])
        vectors = await client.embed(
            ["Lives in Rajkot", "Has a sister"],
            model="gemini-embedding-001",
            task="document",
            dimensions=768,
        )

    kwargs = sent(embed)
    assert kwargs["model"] == "gemini-embedding-001"
    assert kwargs["contents"] == ["Lives in Rajkot", "Has a sister"]
    assert kwargs["config"].output_dimensionality == 768
    assert kwargs["config"].task_type == "RETRIEVAL_DOCUMENT"
    assert vectors == [[0.1, 0.2], [0.3, 0.4]]


async def test_gemini_query_embedding_uses_the_query_task(mock_settings: Settings) -> None:
    client = GeminiClient(mock_settings)
    with patch.object(client.client.aio.models, "embed_content", new_callable=AsyncMock) as embed:
        embed.return_value = embeddings([0.5])
        await client.embed(["where do I live"], model="m", task="query")

    assert sent(embed)["config"].task_type == "RETRIEVAL_QUERY"
    assert sent(embed)["config"].output_dimensionality is None


async def test_gemini_embedding_of_nothing_makes_no_request(mock_settings: Settings) -> None:
    client = GeminiClient(mock_settings)
    with patch.object(client.client.aio.models, "embed_content", new_callable=AsyncMock) as embed:
        assert await client.embed([], model="m", task="document") == []
    embed.assert_not_awaited()


async def test_gemini_embedding_with_a_missing_vector_is_an_error(mock_settings: Settings) -> None:
    client = GeminiClient(mock_settings)
    with patch.object(client.client.aio.models, "embed_content", new_callable=AsyncMock) as embed:
        embed.return_value = embeddings([0.1])  # two texts, one vector
        with pytest.raises(GeminiIntegrationError):
            await client.embed(["a", "b"], model="m", task="document")


async def test_gemini_embedding_network_error_is_retryable_504(mock_settings: Settings) -> None:
    client = GeminiClient(mock_settings)
    with patch.object(client.client.aio.models, "embed_content", new_callable=AsyncMock) as embed:
        embed.side_effect = httpx2.ConnectError("no route")
        with pytest.raises(GeminiIntegrationError) as failure:
            await client.embed(["a"], model="m", task="query")
    assert failure.value.status_code == 504


async def test_a_provider_without_embeddings_says_so(mock_settings: Settings) -> None:
    with pytest.raises(NotImplementedError):
        await OpenRouterClient(mock_settings).embed(["a"], model="m", task="query")


# --- The fake model ----------------------------------------------------------------


def test_smallest_json_fills_required_fields_only() -> None:
    assert smallest_json(SCHEMA) == {
        "summary": FAKE_JSON_TEXT,
        "facts": [],
        "importance": 1,
        "kind": "profile",
    }


async def test_fake_model_answers_a_json_call_with_valid_json() -> None:
    client = FakeClient()
    result = await client.generate_chat(None, ASK, ChatOptions(model="m", json_schema=SCHEMA))
    assert json.loads(result.text)["facts"] == []
    assert client.calls[0].options.json_schema == SCHEMA


async def test_fake_model_returns_a_queued_json_answer_first() -> None:
    client = FakeClient(['{"summary": "Talked about the exam."}'])
    result = await client.generate_chat(None, ASK, ChatOptions(json_schema=SCHEMA))
    assert json.loads(result.text) == {"summary": "Talked about the exam."}


async def test_fake_embeddings_are_repeatable_unit_vectors() -> None:
    client = FakeClient()
    first = await client.embed(["Lives in Rajkot"], model="fake", task="document")
    again = await client.embed(["Lives in Rajkot"], model="fake", task="query", dimensions=32)

    assert first == [fake_embedding("Lives in Rajkot")]
    assert len(first[0]) == FAKE_EMBEDDING_DIMENSIONS and len(again[0]) == 32
    assert math.isclose(cosine(first[0], first[0]), 1.0)
    assert [call.task for call in client.embed_calls] == ["document", "query"]
    assert client.embed_calls[1].dimensions == 32


def test_fake_embeddings_put_texts_that_share_words_closer() -> None:
    fact = fake_embedding("Sister મિહિર lives in Rajkot")
    related = fake_embedding("where does મિહિર live, in Rajkot?")
    unrelated = fake_embedding("exam tomorrow morning at nine")
    assert cosine(fact, related) > cosine(fact, unrelated) + 0.2


def test_fake_embedding_of_text_without_words_is_not_a_zero_vector() -> None:
    assert math.isclose(sum(value * value for value in fake_embedding("👍")), 1.0)


async def test_fake_embeddings_can_be_made_to_fail() -> None:
    client = FakeClient()
    client.embed_error = GeminiIntegrationError("busy", status_code=503)
    with pytest.raises(GeminiIntegrationError):
        await client.embed(["a"], model="fake", task="query")
    assert len(client.embed_calls) == 1
