"""Integration tests for AI generation API routes."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import AsyncClient

from app.api.dependencies import get_ai_service
from app.core.exceptions import ProviderNotConfiguredError
from app.integrations.base import AIGenerationResult
from app.main import app


@pytest.mark.asyncio
async def test_generate_text_openai_endpoint(async_client: AsyncClient) -> None:
    """Verify POST /api/v1/ai/openai/generate endpoint."""
    mock_ai_service = MagicMock()
    mock_ai_service.generate_text = AsyncMock(
        return_value=AIGenerationResult(
            text="Mocked OpenAI generated text.",
            provider="openai",
            model="gpt-4o-mini",
            usage={"prompt_tokens": 12, "completion_tokens": 15, "total_tokens": 27},
            raw_response={"id": "chatcmpl-test"},
        )
    )

    app.dependency_overrides[get_ai_service] = lambda: mock_ai_service

    payload = {
        "prompt": "Explain asynchronous programming in Python.",
        "model": "gpt-4o-mini",
        "temperature": 0.5,
    }
    response = await async_client.post("/api/v1/ai/openai/generate", json=payload)
    assert response.status_code == 200

    data = response.json()
    assert data["success"] is True
    assert data["error"] is None
    assert data["data"]["text"] == "Mocked OpenAI generated text."
    assert data["data"]["provider"] == "openai"
    assert data["data"]["model"] == "gpt-4o-mini"
    assert data["data"]["usage"]["total_tokens"] == 27

    mock_ai_service.generate_text.assert_awaited_once_with(
        provider="openai",
        prompt="Explain asynchronous programming in Python.",
        model="gpt-4o-mini",
        temperature=0.5,
    )
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_generate_text_gemini_endpoint(async_client: AsyncClient) -> None:
    """Verify POST /api/v1/ai/gemini/generate endpoint."""
    mock_ai_service = MagicMock()
    mock_ai_service.generate_text = AsyncMock(
        return_value=AIGenerationResult(
            text="Mocked Gemini generated text.",
            provider="gemini",
            model="gemini-2.5-flash",
            usage={"prompt_tokens": 10, "candidates_tokens": 20, "total_tokens": 30},
        )
    )

    app.dependency_overrides[get_ai_service] = lambda: mock_ai_service

    payload = {"prompt": "What is FastAPI?"}
    response = await async_client.post("/api/v1/ai/gemini/generate", json=payload)
    assert response.status_code == 200

    data = response.json()
    assert data["success"] is True
    assert data["data"]["text"] == "Mocked Gemini generated text."
    assert data["data"]["provider"] == "gemini"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_generate_text_openrouter_endpoint(async_client: AsyncClient) -> None:
    """Verify POST /api/v1/ai/openrouter/generate endpoint."""
    mock_ai_service = MagicMock()
    mock_ai_service.generate_text = AsyncMock(
        return_value=AIGenerationResult(
            text="Mocked OpenRouter generated text.",
            provider="openrouter",
            model="meta-llama/llama-3.3-70b-instruct",
        )
    )

    app.dependency_overrides[get_ai_service] = lambda: mock_ai_service

    payload = {"prompt": "Tell me a programming joke."}
    response = await async_client.post("/api/v1/ai/openrouter/generate", json=payload)
    assert response.status_code == 200

    data = response.json()
    assert data["success"] is True
    assert data["data"]["text"] == "Mocked OpenRouter generated text."
    assert data["data"]["provider"] == "openrouter"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_generate_text_nvidia_nim_endpoint(async_client: AsyncClient) -> None:
    """Verify POST /api/v1/ai/nvidia_nim/generate endpoint."""
    mock_ai_service = MagicMock()
    mock_ai_service.generate_text = AsyncMock(
        return_value=AIGenerationResult(
            text="Mocked NVIDIA NIM generated text.",
            provider="nvidia_nim",
            model="meta/llama-3.3-70b-instruct",
        )
    )

    app.dependency_overrides[get_ai_service] = lambda: mock_ai_service

    payload = {"prompt": "Explain neural graphics."}
    response = await async_client.post("/api/v1/ai/nvidia_nim/generate", json=payload)
    assert response.status_code == 200

    data = response.json()
    assert data["success"] is True
    assert data["data"]["text"] == "Mocked NVIDIA NIM generated text."
    assert data["data"]["provider"] == "nvidia_nim"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_generate_text_unknown_provider_returns_400(async_client: AsyncClient) -> None:
    """Verify unknown provider returns 400 Bad Request."""
    payload = {"prompt": "Hello"}
    response = await async_client.post("/api/v1/ai/unsupported_provider/generate", json=payload)
    assert response.status_code == 400

    data = response.json()
    assert data["success"] is False
    assert data["error"]["code"] == "PROVIDER_NOT_FOUND"


@pytest.mark.asyncio
async def test_generate_text_unconfigured_provider_returns_503(async_client: AsyncClient) -> None:
    """Verify unconfigured provider returns 503 Service Unavailable."""
    mock_ai_service = MagicMock()
    mock_ai_service.generate_text = AsyncMock(side_effect=ProviderNotConfiguredError("openai"))
    app.dependency_overrides[get_ai_service] = lambda: mock_ai_service

    payload = {"prompt": "Hello"}
    response = await async_client.post("/api/v1/ai/openai/generate", json=payload)
    assert response.status_code == 503

    data = response.json()
    assert data["success"] is False
    assert data["error"]["code"] == "PROVIDER_NOT_CONFIGURED"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_generate_text_validation_error_returns_422(async_client: AsyncClient) -> None:
    """Verify empty prompt returns 422 Unprocessable Entity."""
    payload = {"prompt": ""}  # Min length is 1
    response = await async_client.post("/api/v1/ai/openai/generate", json=payload)
    assert response.status_code == 422

    data = response.json()
    assert data["success"] is False
    assert data["error"]["code"] == "VALIDATION_ERROR"
