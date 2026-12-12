"""Unit tests for configuration management."""

import pytest

from app.core.config import Settings


def test_settings_default_values() -> None:
    """Verify default values and types in Settings."""
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        META_ACCESS_TOKEN="",
        WHATSAPP_PHONE_NUMBER_ID="",
        OPENAI_API_KEY="",
        GEMINI_API_KEY="",
        OPENROUTER_API_KEY="",
        NVIDIA_API_KEY="",
        ANTHROPIC_API_KEY="",
    )
    assert settings.META_GRAPH_API_VERSION == "v22.0"
    assert settings.OPENAI_DEFAULT_MODEL == "gpt-4o-mini"
    assert settings.GEMINI_DEFAULT_MODEL == "gemini-3.8-flash"
    assert settings.OPENROUTER_DEFAULT_MODEL == "meta-llama/llama-3.3-70b-instruct"
    assert settings.NVIDIA_NIM_DEFAULT_MODEL == "meta/llama-3.3-70b-instruct"
    assert settings.ANTHROPIC_DEFAULT_MODEL == "claude-sonnet-5-5"
    assert not settings.is_whatsapp_configured
    assert not settings.is_openai_configured
    assert not settings.is_gemini_configured
    assert not settings.is_openrouter_configured
    assert not settings.is_nvidia_nim_configured
    assert not settings.is_anthropic_configured


def test_configurable_meta_graph_api_version() -> None:
    """Verify that Meta Graph API version is configurable and constructs endpoint properly."""
    settings = Settings(
        META_GRAPH_API_VERSION="v21.0",
        WHATSAPP_PHONE_NUMBER_ID="987654321",
    )
    assert settings.META_GRAPH_API_VERSION == "v21.0"
    endpoint = settings.whatsapp_messages_endpoint
    assert endpoint == "https://graph.facebook.com/v21.0/987654321/messages"


def test_configurable_ai_models() -> None:
    """Verify that default model names can be overridden via configuration."""
    settings = Settings(
        OPENAI_DEFAULT_MODEL="gpt-4o",
        GEMINI_DEFAULT_MODEL="gemini-1.5-pro",
        OPENROUTER_DEFAULT_MODEL="anthropic/claude-3.5-sonnet",
        NVIDIA_NIM_DEFAULT_MODEL="nvidia/llama-3.1-nemotron-70b-instruct",
        ANTHROPIC_DEFAULT_MODEL="claude-opus-5-5",
    )
    assert settings.OPENAI_DEFAULT_MODEL == "gpt-4o"
    assert settings.GEMINI_DEFAULT_MODEL == "gemini-1.5-pro"
    assert settings.OPENROUTER_DEFAULT_MODEL == "anthropic/claude-3.5-sonnet"
    assert settings.NVIDIA_NIM_DEFAULT_MODEL == "nvidia/llama-3.1-nemotron-70b-instruct"
    assert settings.ANTHROPIC_DEFAULT_MODEL == "claude-opus-5-5"


def test_provider_configured_detection() -> None:
    """Verify boolean properties correctly detect configured credentials."""
    settings = Settings(
        META_ACCESS_TOKEN="mock_token",
        WHATSAPP_PHONE_NUMBER_ID="12345",
        OPENAI_API_KEY="mock_openai_key",
        GEMINI_API_KEY="mock_gemini_key",
        OPENROUTER_API_KEY="mock_openrouter_key",
        NVIDIA_API_KEY="mock_nvidia_key",
        ANTHROPIC_API_KEY="mock_anthropic_key",
    )
    assert settings.is_whatsapp_configured is True
    assert settings.is_openai_configured is True
    assert settings.is_gemini_configured is True
    assert settings.is_openrouter_configured is True
    assert settings.is_nvidia_nim_configured is True
    assert settings.is_anthropic_configured is True


def test_the_context_budget_replaced_the_message_count(monkeypatch: pytest.MonkeyPatch) -> None:
    """An old .env may still set CONTEXT_MESSAGES: it is ignored, not an error."""
    monkeypatch.setenv("CONTEXT_MESSAGES", "20")
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.CONTEXT_TOKEN_BUDGET == 15500 and settings.SESSION_GAP_MINUTES == 45
    assert not hasattr(settings, "CONTEXT_MESSAGES")
