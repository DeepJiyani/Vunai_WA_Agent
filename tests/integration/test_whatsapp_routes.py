"""Integration tests for WhatsApp Cloud API message and webhook routes."""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.api.dependencies import get_pool, get_whatsapp_service
from app.api.v1 import whatsapp as whatsapp_routes
from app.core.exceptions import AuthenticationError
from tests.conftest import ADMIN_HEADERS

SEND_URL = "/api/v1/whatsapp/messages/text"


async def test_admin_message_is_queued_not_sent(
    app: FastAPI, async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    queue = AsyncMock(return_value=42)
    monkeypatch.setattr(whatsapp_routes, "queue_admin_text", queue)
    pool = MagicMock()
    app.dependency_overrides[get_pool] = lambda: pool

    payload = {"recipient": "+1 (555) 123-4567", "message": "Test outbound message"}
    response = await async_client.post(SEND_URL, json=payload, headers=ADMIN_HEADERS)

    assert response.status_code == 202
    assert response.json()["data"] == {"outbound_id": 42, "status": "queued"}
    queue.assert_awaited_once_with(pool, phone="15551234567", body="Test outbound message")


async def test_admin_message_to_a_number_that_is_not_invited_is_refused(
    app: FastAPI, async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(whatsapp_routes, "queue_admin_text", AsyncMock(return_value=None))
    app.dependency_overrides[get_pool] = lambda: MagicMock()

    payload = {"recipient": "15551234567", "message": "Test"}
    response = await async_client.post(SEND_URL, json=payload, headers=ADMIN_HEADERS)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "USER_NOT_INVITED"


async def test_admin_message_without_a_database_is_503(
    app: FastAPI, async_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(whatsapp_routes, "queue_admin_text", AsyncMock(side_effect=OSError("down")))
    app.dependency_overrides[get_pool] = lambda: MagicMock()

    payload = {"recipient": "15551234567", "message": "Test"}
    response = await async_client.post(SEND_URL, json=payload, headers=ADMIN_HEADERS)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "DATABASE_UNAVAILABLE"


@pytest.mark.asyncio
async def test_send_whatsapp_message_validation_error(
    app: FastAPI, async_client: AsyncClient
) -> None:
    """Verify invalid phone number length or empty message returns 422."""
    app.dependency_overrides[get_pool] = lambda: MagicMock()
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
