"""Unit tests for independent integration modules using mocked responses."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.core.config import Settings
from app.core.exceptions import (
    AuthenticationError,
    ProviderNotConfiguredError,
    RateLimitExceededError,
)
from app.integrations.gemini_client import GeminiClient
from app.integrations.nvidia_nim_client import NvidiaNimClient
from app.integrations.openai_client import OpenAIClient
from app.integrations.openrouter_client import OpenRouterClient
from app.integrations.whatsapp_client import WhatsAppClient


# ==============================================================================
# OpenAI Client Tests
# ==============================================================================
@pytest.mark.asyncio
async def test_openai_generate_text_success(mock_settings: Settings) -> None:
    """Verify OpenAI text generation with mocked response."""
    client = OpenAIClient(mock_settings)

    mock_choice = MagicMock()
    mock_choice.message.content = "OpenAI response test output"
    mock_choice.finish_reason = "stop"

    mock_usage = MagicMock()
    mock_usage.prompt_tokens = 10
    mock_usage.completion_tokens = 20
    mock_usage.total_tokens = 30

    mock_response = MagicMock()
    mock_response.id = "chatcmpl-test-123"
    mock_response.choices = [mock_choice]
    mock_response.usage = mock_usage

    with patch.object(
        client.client.chat.completions, "create", new_callable=AsyncMock
    ) as mock_create:
        mock_create.return_value = mock_response

        result = await client.generate_text("Test prompt", model="gpt-4o", temperature=0.7)

        assert result.text == "OpenAI response test output"
        assert result.provider == "openai"
        assert result.model == "gpt-4o"
        assert result.usage == {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30}
        mock_create.assert_awaited_once_with(
            model="gpt-4o",
            messages=[{"role": "user", "content": "Test prompt"}],
            temperature=0.7,
        )


@pytest.mark.asyncio
async def test_openai_unconfigured_raises_error(unconfigured_settings: Settings) -> None:
    """Verify OpenAI client raises error when unconfigured."""
    client = OpenAIClient(unconfigured_settings)
    with pytest.raises(ProviderNotConfiguredError):
        await client.generate_text("Hello")


@pytest.mark.asyncio
async def test_openai_check_connection(mock_settings: Settings) -> None:
    """Verify OpenAI connection probe reports True on success, False on error."""
    client = OpenAIClient(mock_settings)

    with patch.object(client.client.models, "list", new_callable=AsyncMock) as mock_list:
        mock_list.return_value = MagicMock()
        assert await client.check_connection() is True

        mock_list.side_effect = Exception("Auth failed")
        assert await client.check_connection() is False


# ==============================================================================
# Google Gemini Client Tests
# ==============================================================================
@pytest.mark.asyncio
async def test_gemini_generate_text_success(mock_settings: Settings) -> None:
    """Verify Gemini text generation with mocked response."""
    client = GeminiClient(mock_settings)

    mock_candidate = MagicMock()
    mock_candidate.finish_reason = "STOP"

    mock_usage = MagicMock()
    mock_usage.prompt_token_count = 15
    mock_usage.candidates_token_count = 25
    mock_usage.total_token_count = 40

    mock_response = MagicMock()
    mock_response.text = "Gemini response test output"
    mock_response.candidates = [mock_candidate]
    mock_response.usage_metadata = mock_usage

    with patch.object(
        client.client.aio.models, "generate_content", new_callable=AsyncMock
    ) as mock_gen:
        mock_gen.return_value = mock_response

        result = await client.generate_text("Hello Gemini", model="gemini-2.5-flash")

        assert result.text == "Gemini response test output"
        assert result.provider == "gemini"
        assert result.model == "gemini-2.5-flash"
        assert result.usage == {"prompt_tokens": 15, "candidates_tokens": 25, "total_tokens": 40}


@pytest.mark.asyncio
async def test_gemini_unconfigured_raises_error(unconfigured_settings: Settings) -> None:
    """Verify Gemini client raises error when unconfigured."""
    client = GeminiClient(unconfigured_settings)
    with pytest.raises(ProviderNotConfiguredError):
        await client.generate_text("Hello")


@pytest.mark.asyncio
async def test_gemini_check_connection(mock_settings: Settings) -> None:
    """Verify Gemini connection probe reports True on success, False on error."""
    client = GeminiClient(mock_settings)

    with patch.object(client.client.aio.models, "list", new_callable=AsyncMock) as mock_list:
        mock_list.return_value = MagicMock()
        assert await client.check_connection() is True

        mock_list.side_effect = Exception("Connection error")
        assert await client.check_connection() is False


# ==============================================================================
# OpenRouter Client Tests
# ==============================================================================
@pytest.mark.asyncio
async def test_openrouter_generate_text_success(mock_settings: Settings) -> None:
    """Verify OpenRouter generation via mocked HTTPX."""
    mock_res_json = {
        "id": "gen-12345",
        "model": "meta-llama/llama-3.3-70b-instruct",
        "choices": [{"message": {"content": "OpenRouter test output"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 18, "total_tokens": 30},
    }

    mock_transport = httpx.MockTransport(lambda req: httpx.Response(200, json=mock_res_json))
    mock_http_client = httpx.AsyncClient(transport=mock_transport)

    client = OpenRouterClient(mock_settings, client=mock_http_client)
    result = await client.generate_text("Explain quantum computing")

    assert result.text == "OpenRouter test output"
    assert result.provider == "openrouter"
    assert result.model == "meta-llama/llama-3.3-70b-instruct"
    assert result.usage == {"prompt_tokens": 12, "completion_tokens": 18, "total_tokens": 30}


@pytest.mark.asyncio
async def test_openrouter_auth_error_handling(mock_settings: Settings) -> None:
    """Verify OpenRouter 401 response raises AuthenticationError."""
    mock_transport = httpx.MockTransport(lambda req: httpx.Response(401, text="Invalid API Key"))
    mock_http_client = httpx.AsyncClient(transport=mock_transport)

    client = OpenRouterClient(mock_settings, client=mock_http_client)
    with pytest.raises(AuthenticationError):
        await client.generate_text("Test")


@pytest.mark.asyncio
async def test_openrouter_rate_limit_handling(mock_settings: Settings) -> None:
    """Verify OpenRouter 429 response raises RateLimitExceededError."""
    mock_transport = httpx.MockTransport(lambda req: httpx.Response(429, text="Rate limit reached"))
    mock_http_client = httpx.AsyncClient(transport=mock_transport)

    client = OpenRouterClient(mock_settings, client=mock_http_client)
    with pytest.raises(RateLimitExceededError):
        await client.generate_text("Test")


@pytest.mark.asyncio
async def test_openrouter_check_connection(mock_settings: Settings) -> None:
    """Verify OpenRouter connection probe."""
    mock_transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"data": []}))
    client = OpenRouterClient(mock_settings, client=httpx.AsyncClient(transport=mock_transport))
    assert await client.check_connection() is True


# ==============================================================================
# Meta WhatsApp Client Tests
# ==============================================================================
@pytest.mark.asyncio
async def test_whatsapp_send_text_message_success(mock_settings: Settings) -> None:
    """Verify WhatsApp message dispatch with mocked Graph API response."""
    mock_res_json = {
        "messaging_product": "whatsapp",
        "contacts": [{"input": "15551234567", "wa_id": "15551234567"}],
        "messages": [{"id": "wamid.HBgLMTIzNDU2Nzg5MA=="}],
    }

    mock_transport = httpx.MockTransport(lambda req: httpx.Response(200, json=mock_res_json))
    mock_http_client = httpx.AsyncClient(transport=mock_transport)

    client = WhatsAppClient(mock_settings, client=mock_http_client)
    response = await client.send_text_message(
        recipient="+1 (555) 123-4567",
        message="Hello from integration test!",
    )

    assert response.status == "accepted"
    assert response.message_id == "wamid.HBgLMTIzNDU2Nzg5MA=="
    assert response.recipient == "15551234567"


@pytest.mark.asyncio
async def test_whatsapp_webhook_handshake_verification(mock_settings: Settings) -> None:
    """Verify Meta Webhook handshake validation."""
    client = WhatsAppClient(mock_settings)

    # Valid token & mode
    challenge = client.verify_webhook_handshake(
        mode="subscribe",
        token="test_verify_token",
        challenge="challenge_xyz_987",
    )
    assert challenge == "challenge_xyz_987"

    # Invalid token
    with pytest.raises(AuthenticationError):
        client.verify_webhook_handshake(
            mode="subscribe",
            token="wrong_token",
            challenge="challenge_xyz_987",
        )

    # Invalid mode
    with pytest.raises(AuthenticationError):
        client.verify_webhook_handshake(
            mode="unsubscribe",
            token="test_verify_token",
            challenge="challenge_xyz_987",
        )


def test_whatsapp_parse_incoming_webhook_event(mock_settings: Settings) -> None:
    """Verify parsing of valid incoming WhatsApp webhook payload."""
    client = WhatsAppClient(mock_settings)
    raw_payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "waba_1234567890",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {
                                "display_phone_number": "15551234567",
                                "phone_number_id": "1234567890",
                            },
                            "contacts": [
                                {
                                    "profile": {"name": "Test User"},
                                    "wa_id": "15557654321",
                                }
                            ],
                            "messages": [
                                {
                                    "from": "15557654321",
                                    "id": "wamid.HBgLMTU1NTc2NTQzMjEVAgASGBQz",
                                    "timestamp": "1732350000",
                                    "type": "text",
                                    "text": {"body": "Incoming test message from customer"},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }

    parsed = client.parse_webhook_payload(raw_payload)
    assert parsed.object == "whatsapp_business_account"
    assert len(parsed.entry) == 1
    assert parsed.entry[0].id == "waba_1234567890"

    change = parsed.entry[0].changes[0]
    assert change.field == "messages"
    assert change.value.messages is not None
    assert len(change.value.messages) == 1

    msg = change.value.messages[0]
    assert msg.from_ == "15557654321"
    assert msg.type == "text"
    assert msg.text is not None
    assert msg.text.body == "Incoming test message from customer"


@pytest.mark.asyncio
async def test_whatsapp_check_connection(mock_settings: Settings) -> None:
    """Verify WhatsApp connection probe."""
    mock_transport = httpx.MockTransport(
        lambda req: httpx.Response(200, json={"id": "1234567890", "verified_name": "Test Account"})
    )
    client = WhatsAppClient(mock_settings, client=httpx.AsyncClient(transport=mock_transport))
    assert await client.check_connection() is True


# ==============================================================================
# NVIDIA NIM Client Tests
# ==============================================================================
@pytest.mark.asyncio
async def test_nvidia_nim_generate_text_success(mock_settings: Settings) -> None:
    """Verify NVIDIA NIM text generation with mocked OpenAI-compatible response."""
    mock_client = MagicMock()
    mock_choice = MagicMock()
    mock_choice.message.content = "NVIDIA NIM response test output"
    mock_choice.finish_reason = "stop"

    mock_usage = MagicMock()
    mock_usage.prompt_tokens = 15
    mock_usage.completion_tokens = 25
    mock_usage.total_tokens = 40

    mock_response = MagicMock()
    mock_response.id = "chatcmpl-nim-123"
    mock_response.choices = [mock_choice]
    mock_response.usage = mock_usage

    mock_client.chat.completions.create = AsyncMock(return_value=mock_response)

    client = NvidiaNimClient(mock_settings, client=mock_client)
    result = await client.generate_text(
        "Test prompt for NIM",
        model="meta/llama-3.3-70b-instruct",
        temperature=0.6,
    )

    assert result.text == "NVIDIA NIM response test output"
    assert result.provider == "nvidia_nim"
    assert result.model == "meta/llama-3.3-70b-instruct"
    assert result.usage == {"prompt_tokens": 15, "completion_tokens": 25, "total_tokens": 40}
    mock_client.chat.completions.create.assert_awaited_once_with(
        model="meta/llama-3.3-70b-instruct",
        messages=[{"role": "user", "content": "Test prompt for NIM"}],
        temperature=0.6,
    )


@pytest.mark.asyncio
async def test_nvidia_nim_unconfigured_raises_error(
    unconfigured_settings: Settings,
) -> None:
    """Verify NVIDIA NIM client raises error when unconfigured."""
    client = NvidiaNimClient(unconfigured_settings)
    with pytest.raises(ProviderNotConfiguredError):
        await client.generate_text("Hello")


@pytest.mark.asyncio
async def test_nvidia_nim_check_connection(mock_settings: Settings) -> None:
    """Verify NVIDIA NIM connection probe reports True on success, False on error."""
    mock_client = MagicMock()
    mock_client.models.list = AsyncMock(return_value=MagicMock())

    client = NvidiaNimClient(mock_settings, client=mock_client)
    assert await client.check_connection() is True

    mock_client.models.list.side_effect = Exception("Auth failed")
    assert await client.check_connection() is False
