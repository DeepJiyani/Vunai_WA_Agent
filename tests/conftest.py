"""Shared Pytest fixtures and configuration."""

from collections.abc import AsyncGenerator

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.bootstrap import build_services, close_services
from app.core.config import Settings
from app.main import create_app

ADMIN_KEY = "test-admin-key-0123456789abcdefghij"
ADMIN_HEADERS = {"X-Admin-Key": ADMIN_KEY}


@pytest.fixture
def mock_settings() -> Settings:
    """Fixture providing a mock Settings instance with known test values."""
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        ENVIRONMENT="testing",
        ADMIN_API_KEY=ADMIN_KEY,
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
        GEMINI_DEFAULT_MODEL="gemini-3.8-flash",
        OPENROUTER_API_KEY="test_openrouter_key",
        OPENROUTER_DEFAULT_MODEL="meta-llama/llama-3.3-70b-instruct",
        NVIDIA_API_KEY="test_nvidia_key",
        NVIDIA_NIM_DEFAULT_MODEL="meta/llama-3.3-70b-instruct",
        ANTHROPIC_API_KEY="test_anthropic_key",
        ANTHROPIC_DEFAULT_MODEL="claude-sonnet-5-5",
    )


@pytest.fixture
def unconfigured_settings() -> Settings:
    """Fixture providing an empty Settings instance with no API credentials."""
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        ENVIRONMENT="testing",
        ADMIN_API_KEY=ADMIN_KEY,
        META_ACCESS_TOKEN="",
        WHATSAPP_PHONE_NUMBER_ID="",
        OPENAI_API_KEY="",
        GEMINI_API_KEY="",
        OPENROUTER_API_KEY="",
        NVIDIA_API_KEY="",
        ANTHROPIC_API_KEY="",
    )


@pytest.fixture
async def app(mock_settings: Settings) -> AsyncGenerator[FastAPI, None]:
    """A fresh app per test, with its shared services but without the database."""
    application = create_app(mock_settings)
    application.state.services = build_services(mock_settings)
    yield application
    await close_services(application.state.services)


@pytest.fixture
async def async_client(app: FastAPI) -> AsyncGenerator[AsyncClient, None]:
    """HTTP client for ``app``; sends no admin key unless a test adds ADMIN_HEADERS."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
