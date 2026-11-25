"""Integration tests for application health endpoints and API documentation."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.dependencies import get_ai_service, get_app_settings, get_whatsapp_service
from app.core.config import Settings
from app.main import app


@pytest.mark.asyncio
async def test_health_endpoint_default(async_client: AsyncClient) -> None:
    """Verify health endpoint returns 200 with provider configuration states."""
    response = await async_client.get("/api/v1/health")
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

    # In default check, configured is True and connected is None (probe not requested)
    assert providers["whatsapp"]["configured"] is True
    assert providers["whatsapp"]["connected"] is None
    assert providers["openai"]["configured"] is True
    assert providers["openai"]["connected"] is None
    assert providers["nvidia_nim"]["configured"] is True
    assert providers["nvidia_nim"]["connected"] is None


@pytest.mark.asyncio
async def test_health_endpoint_with_connectivity_check(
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
        }
    )

    mock_wa = MagicMock()
    mock_wa.check_connection = AsyncMock(return_value=True)

    app.dependency_overrides[get_app_settings] = lambda: mock_settings
    app.dependency_overrides[get_ai_service] = lambda: mock_ai
    app.dependency_overrides[get_whatsapp_service] = lambda: mock_wa

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/api/v1/health?check_connectivity=true")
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

    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_health_endpoint_unconfigured_providers(
    unconfigured_settings: Settings,
) -> None:
    """Verify health endpoint accurately reflects unconfigured credentials."""
    app.dependency_overrides[get_app_settings] = lambda: unconfigured_settings
    transport = ASGITransport(app=app)

    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/api/v1/health")
        assert response.status_code == 200

        data = response.json()["data"]
        providers = data["providers"]

        assert providers["whatsapp"]["configured"] is False
        assert providers["whatsapp"]["status"] == "not_configured"
        assert providers["openai"]["configured"] is False
        assert providers["gemini"]["configured"] is False
        assert providers["openrouter"]["configured"] is False
        assert providers["nvidia_nim"]["configured"] is False

    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_openapi_documentation_accessible(async_client: AsyncClient) -> None:
    """Verify Swagger UI and OpenAPI schema endpoints are accessible."""
    docs_response = await async_client.get("/docs")
    assert docs_response.status_code == 200

    schema_response = await async_client.get("/openapi.json")
    assert schema_response.status_code == 200
    schema = schema_response.json()
    assert "paths" in schema
    assert "/api/v1/health" in schema["paths"]
