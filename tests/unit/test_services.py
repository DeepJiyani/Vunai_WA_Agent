"""Unit tests for AIService and WhatsAppService orchestration layers."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from app.core.config import Settings
from app.core.exceptions import ProviderNotFoundError
from app.integrations.base import AIGenerationResult
from app.services.ai_service import AIService
from app.services.whatsapp_service import WhatsAppService


@pytest.mark.asyncio
async def test_ai_service_provider_resolution(mock_settings: Settings) -> None:
    """Verify AIService resolves known providers and rejects unknown ones."""
    service = AIService(mock_settings)

    assert service.get_provider_client("openai") is not None
    assert service.get_provider_client("gemini") is not None
    assert service.get_provider_client("openrouter") is not None
    assert service.get_provider_client("nvidia_nim") is not None
    assert service.get_provider_client("nvidia") is not None
    assert service.get_provider_client("claude") is not None
    assert service.get_provider_client("anthropic") is not None

    with pytest.raises(ProviderNotFoundError):
        service.get_provider_client("unknown_provider")


@pytest.mark.asyncio
async def test_ai_service_direct_delegation_no_fallback(mock_settings: Settings) -> None:
    """Verify AIService delegates to the specified provider without fallback logic."""
    mock_openai = MagicMock()
    mock_openai.generate_text = AsyncMock(
        return_value=AIGenerationResult(
            text="OpenAI result", provider="openai", model="gpt-4o-mini"
        )
    )

    mock_gemini = MagicMock()
    mock_gemini.generate_text = AsyncMock()

    mock_openrouter = MagicMock()
    mock_openrouter.generate_text = AsyncMock()

    mock_claude = MagicMock()
    mock_claude.generate_text = AsyncMock()

    service = AIService(
        mock_settings,
        openai_client=mock_openai,
        gemini_client=mock_gemini,
        openrouter_client=mock_openrouter,
        claude_client=mock_claude,
    )

    result = await service.generate_text(
        provider="openai",
        prompt="Test prompt",
        model="gpt-4o-mini",
    )

    assert result.text == "OpenAI result"
    mock_openai.generate_text.assert_awaited_once_with(
        prompt="Test prompt", model="gpt-4o-mini", temperature=None
    )
    mock_gemini.generate_text.assert_not_called()
    mock_openrouter.generate_text.assert_not_called()
    mock_claude.generate_text.assert_not_called()


@pytest.mark.asyncio
async def test_ai_service_claude_delegation_no_fallback(mock_settings: Settings) -> None:
    """Verify AIService delegates Claude requests directly without invoking other providers."""
    mock_openai = MagicMock()
    mock_openai.generate_text = AsyncMock()

    mock_claude = MagicMock()
    mock_claude.generate_text = AsyncMock(
        return_value=AIGenerationResult(
            text="Claude result", provider="claude", model="claude-sonnet-5-5"
        )
    )

    service = AIService(
        mock_settings,
        openai_client=mock_openai,
        claude_client=mock_claude,
    )

    result = await service.generate_text(
        provider="claude",
        prompt="Hello Claude",
        model="claude-sonnet-5-5",
    )

    assert result.text == "Claude result"
    assert result.provider == "claude"
    mock_claude.generate_text.assert_awaited_once_with(
        prompt="Hello Claude", model="claude-sonnet-5-5", temperature=None
    )
    mock_openai.generate_text.assert_not_called()


@pytest.mark.asyncio
async def test_ai_service_check_all_connections(mock_settings: Settings) -> None:
    """Verify AIService queries all providers concurrently for health checks."""
    mock_openai = MagicMock()
    mock_openai.check_connection = AsyncMock(return_value=True)

    mock_gemini = MagicMock()
    mock_gemini.check_connection = AsyncMock(return_value=True)

    mock_openrouter = MagicMock()
    mock_openrouter.check_connection = AsyncMock(return_value=False)

    mock_nvidia = MagicMock()
    mock_nvidia.check_connection = AsyncMock(return_value=True)

    mock_claude = MagicMock()
    mock_claude.check_connection = AsyncMock(return_value=True)

    service = AIService(
        mock_settings,
        openai_client=mock_openai,
        gemini_client=mock_gemini,
        openrouter_client=mock_openrouter,
        nvidia_nim_client=mock_nvidia,
        claude_client=mock_claude,
    )

    results = await service.check_all_connections()
    assert results == {
        "openai": True,
        "gemini": True,
        "openrouter": False,
        "nvidia_nim": True,
        "claude": True,
    }


@pytest.mark.asyncio
async def test_whatsapp_service_delegations(mock_settings: Settings) -> None:
    """Verify WhatsAppService delegates operations cleanly to WhatsAppClient."""
    mock_client = MagicMock()
    mock_client.send_text_message = AsyncMock(return_value="sent_ok")
    mock_client.verify_webhook_handshake = MagicMock(return_value="challenge_123")
    mock_client.check_connection = AsyncMock(return_value=True)

    service = WhatsAppService(mock_settings, client=mock_client)

    # Message send
    res = await service.send_text_message("12345", "Hello")
    assert res == "sent_ok"
    mock_client.send_text_message.assert_awaited_once_with(
        recipient="12345", message="Hello", preview_url=False
    )

    # Webhook handshake
    challenge = service.verify_webhook("subscribe", "tok", "challenge_123")
    assert challenge == "challenge_123"
    mock_client.verify_webhook_handshake.assert_called_once_with(
        mode="subscribe", token="tok", challenge="challenge_123"
    )

    # Health check
    assert await service.check_connection() is True
