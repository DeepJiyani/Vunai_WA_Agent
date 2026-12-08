"""Routes that send messages or call a model need the admin key (U7)."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.api.dependencies import get_ai_service, get_app_settings, get_pool
from app.api.v1 import whatsapp as whatsapp_routes
from app.core.config import Settings
from app.integrations.base import AIGenerationResult
from tests.conftest import ADMIN_HEADERS, ADMIN_KEY

SEND = ("/api/v1/whatsapp/messages/text", {"recipient": "15551234567", "message": "hi"})
GENERATE = ("/api/v1/ai/gemini/generate", {"prompt": "hi"})


@pytest.fixture
def mocks(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> tuple[AsyncMock, MagicMock]:
    """The send route's queueing function and the AI service, both replaced."""
    queue = AsyncMock(return_value=7)
    monkeypatch.setattr(whatsapp_routes, "queue_admin_text", queue)
    app.dependency_overrides[get_pool] = lambda: MagicMock()
    ai = MagicMock()
    ai.generate_text = AsyncMock(
        return_value=AIGenerationResult(text="ok", provider="gemini", model="m")
    )
    app.dependency_overrides[get_ai_service] = lambda: ai
    return queue, ai


@pytest.mark.parametrize("route", [SEND, GENERATE], ids=["send", "generate"])
@pytest.mark.parametrize(
    "headers",
    [{}, {"X-Admin-Key": "wrong"}, {"X-Admin-Key": ADMIN_KEY + "x"}, {"X-Admin-Key": ""}],
    ids=["none", "wrong", "longer", "empty"],
)
async def test_refused_without_the_right_key(
    async_client: AsyncClient,
    mocks: tuple[AsyncMock, MagicMock],
    route: tuple[str, dict[str, str]],
    headers: dict[str, str],
) -> None:
    path, payload = route
    response = await async_client.post(path, json=payload, headers=headers)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "ADMIN_KEY_REQUIRED"
    queue, ai = mocks
    queue.assert_not_awaited()
    ai.generate_text.assert_not_awaited()


@pytest.mark.parametrize("route", [SEND, GENERATE], ids=["send", "generate"])
async def test_refused_when_no_key_is_configured(
    app: FastAPI,
    async_client: AsyncClient,
    mock_settings: Settings,
    mocks: tuple[AsyncMock, MagicMock],
    route: tuple[str, dict[str, str]],
) -> None:
    no_key = mock_settings.model_copy(update={"ADMIN_API_KEY": ""})
    app.dependency_overrides[get_app_settings] = lambda: no_key
    path, payload = route
    for headers in ({}, {"X-Admin-Key": ""}, ADMIN_HEADERS):
        assert (await async_client.post(path, json=payload, headers=headers)).status_code == 401


@pytest.mark.parametrize("route", [SEND, GENERATE], ids=["send", "generate"])
async def test_accepted_with_the_right_key(
    async_client: AsyncClient,
    mocks: tuple[AsyncMock, MagicMock],
    route: tuple[str, dict[str, str]],
) -> None:
    path, payload = route
    response = await async_client.post(path, json=payload, headers=ADMIN_HEADERS)
    assert response.status_code == (202 if route is SEND else 200)
