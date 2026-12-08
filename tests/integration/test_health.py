"""Integration tests for application health endpoints and API documentation."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.dependencies import get_ai_service, get_app_settings, get_whatsapp_service
from app.bootstrap import build_services, close_services
from app.core.config import Settings
from app.main import create_app
from tests.conftest import ADMIN_HEADERS


@pytest.mark.asyncio
async def test_health_endpoint_default(async_client: AsyncClient) -> None:
    """With the admin key, health returns 200 with provider configuration states."""
    response = await async_client.get("/api/v1/health", headers=ADMIN_HEADERS)
    assert response.status_code == 200

    payload = response.json()
    assert payload["success"] is True
    assert payload["error"] is None
    assert "timestamp" in payload

    data = payload["data"]
    assert data["status"] == "healthy"
    assert data["environment"] == "testing"

    providers = data["providers"]
    assert "whatsapp" in providers
    assert "openai" in providers
    assert "gemini" in providers
    assert "openrouter" in providers
    assert "nvidia_nim" in providers
    assert "claude" in providers

    # In default check, configured is True and connected is None (probe not requested)
    assert providers["whatsapp"]["configured"] is True
    assert providers["whatsapp"]["connected"] is None
    assert providers["openai"]["configured"] is True
    assert providers["openai"]["connected"] is None
    assert providers["nvidia_nim"]["configured"] is True
    assert providers["nvidia_nim"]["connected"] is None
    assert providers["claude"]["configured"] is True
    assert providers["claude"]["connected"] is None


@pytest.mark.asyncio
async def test_health_endpoint_with_connectivity_check(
    app: FastAPI,
    mock_settings: Settings,
) -> None:
    """Verify health endpoint populates connected status when query param is True."""
    mock_ai = MagicMock()
    mock_ai.check_all_connections = AsyncMock(
        return_value={
            "openai": True,
            "gemini": True,
            "openrouter": False,
            "nvidia_nim": True,
            "claude": True,
        }
    )

    mock_wa = MagicMock()
    mock_wa.check_connection = AsyncMock(return_value=True)

    app.dependency_overrides[get_app_settings] = lambda: mock_settings
    app.dependency_overrides[get_ai_service] = lambda: mock_ai
    app.dependency_overrides[get_whatsapp_service] = lambda: mock_wa

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/api/v1/health?check_connectivity=true", headers=ADMIN_HEADERS)
        assert response.status_code == 200

        payload = response.json()
        data = payload["data"]
        providers = data["providers"]

        assert providers["whatsapp"]["connected"] is True
        assert providers["whatsapp"]["status"] == "connected"
        assert providers["openai"]["connected"] is True
        assert providers["openai"]["status"] == "connected"
        assert providers["gemini"]["connected"] is True
        assert providers["gemini"]["status"] == "connected"
        assert providers["openrouter"]["connected"] is False
        assert providers["openrouter"]["status"] == "unreachable"
        assert providers["nvidia_nim"]["connected"] is True
        assert providers["nvidia_nim"]["status"] == "connected"
        assert providers["claude"]["connected"] is True
        assert providers["claude"]["status"] == "connected"

    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_health_endpoint_unconfigured_providers(
    app: FastAPI,
    unconfigured_settings: Settings,
) -> None:
    """Verify health endpoint accurately reflects unconfigured credentials."""
    app.dependency_overrides[get_app_settings] = lambda: unconfigured_settings
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/api/v1/health", headers=ADMIN_HEADERS)
        assert response.status_code == 200

        data = response.json()["data"]
        providers = data["providers"]

        assert providers["whatsapp"]["configured"] is False
        assert providers["whatsapp"]["status"] == "not_configured"
        assert providers["openai"]["configured"] is False
        assert providers["gemini"]["configured"] is False
        assert providers["openrouter"]["configured"] is False
        assert providers["nvidia_nim"]["configured"] is False
        assert providers["claude"]["configured"] is False

    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_public_health_shows_only_status_and_version(async_client: AsyncClient) -> None:
    """Without the admin key, health says the app is up and nothing more."""
    for headers in ({}, {"X-Admin-Key": "wrong-key"}):
        response = await async_client.get("/api/v1/health", headers=headers)
        assert response.status_code == 200
        assert set(response.json()["data"]) == {"status", "version"}


@pytest.mark.asyncio
async def test_connectivity_check_needs_admin_key(app: FastAPI, async_client: AsyncClient) -> None:
    """Provider probes make outbound calls, so the public may not trigger them."""
    mock_ai = MagicMock()
    mock_ai.check_all_connections = AsyncMock(return_value={})
    app.dependency_overrides[get_ai_service] = lambda: mock_ai

    response = await async_client.get("/api/v1/health?check_connectivity=true")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "ADMIN_KEY_REQUIRED"
    mock_ai.check_all_connections.assert_not_awaited()


@pytest.mark.asyncio
async def test_docs_are_off_by_default(async_client: AsyncClient) -> None:
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert (await async_client.get(path)).status_code == 404


@pytest.mark.asyncio
async def test_docs_served_when_enabled(mock_settings: Settings) -> None:
    settings = mock_settings.model_copy(update={"DOCS_ENABLED": True})
    docs_app = create_app(settings)
    docs_app.state.services = build_services(settings)
    try:
        transport = ASGITransport(app=docs_app)
        async with AsyncClient(transport=transport, base_url="http://testserver") as client:
            assert (await client.get("/docs")).status_code == 200
            assert (await client.get("/redoc")).status_code == 200
            schema = (await client.get("/openapi.json")).json()
            assert "/api/v1/health" in schema["paths"]
    finally:
        await close_services(docs_app.state.services)


@pytest.mark.asyncio
async def test_no_cors_headers_for_other_sites(async_client: AsyncClient) -> None:
    origin = {"Origin": "https://evil.example"}
    response = await async_client.get("/api/v1/health", headers=origin)
    assert "access-control-allow-origin" not in response.headers
    preflight = await async_client.options(
        "/api/v1/whatsapp/messages/text",
        headers={**origin, "Access-Control-Request-Method": "POST"},
    )
    assert "access-control-allow-origin" not in preflight.headers
