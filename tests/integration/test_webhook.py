"""The Meta webhook: signature always checked, unusable bodies answered with 200 (U3 to U6)."""

import json
import logging
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.api.dependencies import get_app_settings
from app.core.config import Settings
from app.core.security import generate_meta_signature

URL = "/api/v1/whatsapp/webhook"
FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
SECRET = "test_app_secret_abc123"  # mock_settings.WHATSAPP_APP_SECRET


def signed(body: bytes, secret: str = SECRET) -> dict[str, str]:
    return {
        "X-Hub-Signature-256": generate_meta_signature(body, secret),
        "Content-Type": "application/json",
    }


async def post(client: AsyncClient, body: bytes, headers: dict[str, str] | None = None):
    return await client.post(
        URL, content=body, headers=signed(body) if headers is None else headers
    )


@pytest.mark.parametrize("body", [b"not json at all", b"{broken", b"\xff\xfe\x00"])
async def test_signed_body_that_is_not_json_is_ignored(
    async_client: AsyncClient, body: bytes
) -> None:
    response = await post(async_client, body)
    assert response.status_code == 200
    assert response.json()["data"]["status"] == "ignored"


@pytest.mark.parametrize(
    "payload",
    [
        [],
        ["a", "list"],
        {"entry": []},
        {"object": "whatsapp_business_account", "entry": "not-a-list"},
        {"object": "page", "entry": []},
    ],
)
async def test_signed_json_of_the_wrong_shape_is_ignored(
    async_client: AsyncClient, payload: object
) -> None:
    response = await post(async_client, json.dumps(payload).encode())
    assert response.status_code == 200
    assert response.json()["data"]["status"] == "ignored"


async def test_unsigned_garbage_is_still_rejected(async_client: AsyncClient) -> None:
    response = await post(async_client, b"not json", headers={})
    assert response.status_code == 403


async def test_missing_signature_is_rejected(async_client: AsyncClient) -> None:
    body = (FIXTURES / "webhook_text_message.json").read_bytes()
    response = await post(async_client, body, headers={"Content-Type": "application/json"})
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "INVALID_SIGNATURE"


async def test_wrong_signature_is_rejected(async_client: AsyncClient) -> None:
    body = (FIXTURES / "webhook_text_message.json").read_bytes()
    response = await post(async_client, body, headers=signed(body, "some-other-secret"))
    assert response.status_code == 403


async def test_no_app_secret_configured_rejects_everything(
    app: FastAPI, async_client: AsyncClient, mock_settings: Settings
) -> None:
    no_secret = mock_settings.model_copy(update={"WHATSAPP_APP_SECRET": ""})
    app.dependency_overrides[get_app_settings] = lambda: no_secret
    body = (FIXTURES / "webhook_text_message.json").read_bytes()
    for headers in (signed(body, ""), signed(body), {}):
        assert (await post(async_client, body, headers=headers)).status_code == 403


async def test_message_is_logged_without_its_text(
    async_client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    body = (FIXTURES / "webhook_text_message.json").read_bytes()
    with caplog.at_level(logging.INFO):
        response = await post(async_client, body)
    assert response.status_code == 200
    assert response.json()["data"]["status"] == "received"

    logged = caplog.text
    assert "wamid.TEST_TEXT_0001" in logged
    assert "type=text" in logged
    assert "...4567" in logged
    assert "યાદ" not in logged and "15551234567" not in logged


async def test_status_update_is_received(
    async_client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    body = (FIXTURES / "webhook_status.json").read_bytes()
    with caplog.at_level(logging.INFO):
        response = await post(async_client, body)
    assert response.json()["data"]["status"] == "received"
    assert "wamid.TEST_OUT_0001" in caplog.text and "delivered" in caplog.text
