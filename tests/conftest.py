"""Shared Pytest fixtures and configuration."""

from collections.abc import AsyncGenerator

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.dependencies import get_app_settings
from app.core.config import Settings
from app.main import app


@pytest.fixture
def mock_settings() -> Settings:
    """Fixture providing a mock Settings instance with known test values."""
    return Settings(
        ENVIRONMENT="testing",
        HOST="127.0.0.1",
        PORT=8000,
        LOG_LEVEL="DEBUG",
        META_ACCESS_TOKEN="test_meta_token",
        META_GRAPH_API_VERSION="v22.0",
        WHATSAPP_PHONE_NUMBER_ID="1234567890",
        WHATSAPP_ACCOUNT_ID="waba_1234567890",
        WHATSAPP_VERIFY_TOKEN="test_verify_token",
        WHATSAPP_APP_SECRET="test_app_secret_abc123",
        OPENAI_API_KEY="test_openai_key",
        OPENAI_DEFAULT_MODEL="gpt-4o-mini",
        GEMINI_API_KEY="test_gemini_key",
        GEMINI_DEFAULT_MODEL="gemini-2.5-flash",
        OPENROUTER_API_KEY="test_openrouter_key",
        OPENROUTER_DEFAULT_MODEL="meta-llama/llama-3.3-70b-instruct",
        NVIDIA_API_KEY="test_nvidia_key",
        NVIDIA_NIM_DEFAULT_MODEL="meta/llama-3.3-70b-instruct",
    )


@pytest.fixture
def unconfigured_settings() -> Settings:
    """Fixture providing an empty Settings instance with no API credentials."""
    return Settings(
        ENVIRONMENT="testing",
        META_ACCESS_TOKEN="",
        WHATSAPP_PHONE_NUMBER_ID="",
        OPENAI_API_KEY="",
        GEMINI_API_KEY="",
        OPENROUTER_API_KEY="",
        NVIDIA_API_KEY="",
    )


@pytest.fixture
async def async_client(mock_settings: Settings) -> AsyncGenerator[AsyncClient, None]:
    """Asynchronous HTTP test client with overridden application settings."""
    app.dependency_overrides[get_app_settings] = lambda: mock_settings
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.clear()
