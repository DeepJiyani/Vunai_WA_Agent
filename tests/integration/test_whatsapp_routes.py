"""Integration tests for WhatsApp Cloud API message and webhook routes."""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.api.dependencies import get_whatsapp_service
from app.core.config import Settings
from app.core.exceptions import AuthenticationError, ProviderNotConfiguredError
from app.core.security import generate_meta_signature
from app.schemas.whatsapp import SendMessageResponse
from tests.conftest import ADMIN_HEADERS


@pytest.mark.asyncio
async def test_send_whatsapp_message_endpoint_success(
    app: FastAPI, async_client: AsyncClient
) -> None:
    """Verify POST /api/v1/whatsapp/messages/text returns accepted status."""
    mock_wa_service = MagicMock()
    mock_wa_service.send_text_message = AsyncMock(
        return_value=SendMessageResponse(
            messaging_product="whatsapp",
            message_id="wamid.HBgLMTIzNDU2Nzg5MA==",
            recipient="15551234567",
            status="accepted",
        )
    )

    app.dependency_overrides[get_whatsapp_service] = lambda: mock_wa_service

    payload = {
        "recipient": "+1 (555) 123-4567",
        "message": "Test outbound message",
        "preview_url": False,
    }
    response = await async_client.post(
        "/api/v1/whatsapp/messages/text", json=payload, headers=ADMIN_HEADERS
    )
    assert response.status_code == 200

    data = response.json()
    assert data["success"] is True
    assert data["data"]["message_id"] == "wamid.HBgLMTIzNDU2Nzg5MA=="
    assert data["data"]["recipient"] == "15551234567"
    assert data["data"]["status"] == "accepted"

    mock_wa_service.send_text_message.assert_awaited_once_with(
        recipient="+1 (555) 123-4567",
        message="Test outbound message",
        preview_url=False,
    )
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_send_whatsapp_message_unconfigured_returns_503(
    app: FastAPI,
    async_client: AsyncClient,
) -> None:
    """Verify unconfigured WhatsApp credentials return 503."""
    mock_wa_service = MagicMock()
    mock_wa_service.send_text_message = AsyncMock(
        side_effect=ProviderNotConfiguredError("whatsapp")
    )
    app.dependency_overrides[get_whatsapp_service] = lambda: mock_wa_service

    payload = {"recipient": "15551234567", "message": "Test"}
    response = await async_client.post(
        "/api/v1/whatsapp/messages/text", json=payload, headers=ADMIN_HEADERS
    )
    assert response.status_code == 503

    data = response.json()
    assert data["success"] is False
    assert data["error"]["code"] == "PROVIDER_NOT_CONFIGURED"
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_send_whatsapp_message_validation_error(async_client: AsyncClient) -> None:
    """Verify invalid phone number length or empty message returns 422."""
    payload = {"recipient": "12", "message": ""}
    response = await async_client.post(
        "/api/v1/whatsapp/messages/text", json=payload, headers=ADMIN_HEADERS
    )
    assert response.status_code == 422

    data = response.json()
    assert data["success"] is False
    assert data["error"]["code"] == "VALIDATION_ERROR"


@pytest.mark.asyncio
async def test_webhook_handshake_endpoint_success(async_client: AsyncClient) -> None:
    """Verify GET /api/v1/whatsapp/webhook returns challenge string in plain text."""
    params = {
        "hub.mode": "subscribe",
        "hub.verify_token": "test_verify_token",
        "hub.challenge": "challenge_string_12345",
    }
    response = await async_client.get("/api/v1/whatsapp/webhook", params=params)
    assert response.status_code == 200
    assert response.text == "challenge_string_12345"
    assert response.headers["content-type"].startswith("text/plain")


@pytest.mark.asyncio
async def test_webhook_handshake_invalid_token_returns_401(
    app: FastAPI,
    async_client: AsyncClient,
) -> None:
    """Verify GET /api/v1/whatsapp/webhook with wrong token returns 401."""
    mock_wa_service = MagicMock()
    mock_wa_service.verify_webhook.side_effect = AuthenticationError("Invalid verify token")
    app.dependency_overrides[get_whatsapp_service] = lambda: mock_wa_service

    params = {
        "hub.mode": "subscribe",
        "hub.verify_token": "wrong_token",
        "hub.challenge": "challenge_123",
    }
    response = await async_client.get("/api/v1/whatsapp/webhook", params=params)
    assert response.status_code == 401
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_receive_webhook_event_with_valid_signature(
    async_client: AsyncClient,
    mock_settings: Settings,
) -> None:
    """Verify POST /api/v1/whatsapp/webhook accepts valid event with valid HMAC-SHA256 signature."""
    raw_event = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "waba_1234567890",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {"phone_number_id": "1234567890"},
                            "contacts": [{"profile": {"name": "Alice"}, "wa_id": "15551234567"}],
                            "messages": [
                                {
                                    "from": "15551234567",
                                    "id": "wamid.12345",
                                    "timestamp": "1732350000",
                                    "type": "text",
                                    "text": {"body": "Hello API!"},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }

    body_bytes = json.dumps(raw_event).encode("utf-8")
    signature = generate_meta_signature(body_bytes, mock_settings.WHATSAPP_APP_SECRET)

    headers = {
        "X-Hub-Signature-256": signature,
        "Content-Type": "application/json",
    }
    response = await async_client.post(
        "/api/v1/whatsapp/webhook",
        content=body_bytes,
        headers=headers,
    )
    assert response.status_code == 200

    data = response.json()
    assert data["success"] is True
    assert data["data"]["status"] == "received"
    assert data["data"]["entry_count"] == 1


@pytest.mark.asyncio
async def test_receive_webhook_event_with_invalid_signature_returns_403(
    async_client: AsyncClient,
) -> None:
    """Verify POST /api/v1/whatsapp/webhook rejects tampered signature with 403."""
    raw_event = {"object": "whatsapp_business_account", "entry": []}
    body_bytes = json.dumps(raw_event).encode("utf-8")

    headers = {
        "X-Hub-Signature-256": "sha256=invalid_tampered_signature_hex",
        "Content-Type": "application/json",
    }
    response = await async_client.post(
        "/api/v1/whatsapp/webhook",
        content=body_bytes,
        headers=headers,
    )
    assert response.status_code == 403

    data = response.json()
    assert data["success"] is False
    assert data["error"]["code"] == "INVALID_SIGNATURE"


@pytest.mark.asyncio
async def test_receive_webhook_event_missing_signature_returns_403(
    async_client: AsyncClient,
) -> None:
    """Verify POST /api/v1/whatsapp/webhook rejects missing signature when app secret is set."""
    raw_event = {"object": "whatsapp_business_account", "entry": []}
    response = await async_client.post("/api/v1/whatsapp/webhook", json=raw_event)
    assert response.status_code == 403

    data = response.json()
    assert data["success"] is False
    assert data["error"]["code"] == "INVALID_SIGNATURE"
