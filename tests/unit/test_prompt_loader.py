"""Unit tests for prompt loading, rendering and versioning."""

from dataclasses import replace
from datetime import datetime

import pytest

from app.bot.prompt_loader import (
    IST,
    SUPPORTED_PROVIDERS,
    SYSTEM_PLACEHOLDERS,
    TURN_PLACEHOLDERS,
    PromptConfigError,
    format_now,
    load_prompt,
)

NOW = datetime(2026, 11, 28, 19, 45, tzinfo=IST)


@pytest.mark.parametrize("provider", SUPPORTED_PROVIDERS)
def test_every_provider_prompt_loads_and_renders(provider: str) -> None:
    bundle = load_prompt(provider)
    rendered = bundle.render(NOW, "HINT-TEXT")

    for placeholder in SYSTEM_PLACEHOLDERS + TURN_PLACEHOLDERS:
        assert placeholder not in rendered.text
    assert "HINT-TEXT" in rendered.per_turn
    assert "Saturday, 28 November 2026, 7:45 PM IST" in rendered.per_turn
    assert bundle.settings.model


@pytest.mark.parametrize("provider", SUPPORTED_PROVIDERS)
def test_fixed_part_is_identical_across_turns(provider: str) -> None:
    """Anything per-turn in the fixed part would stop the provider caching it."""
    bundle = load_prompt(provider)
    first = bundle.render(NOW, "first hint")
    later = bundle.render(datetime(2027, 1, 1, tzinfo=IST), "second hint")
    assert first.fixed == later.fixed
    assert first.per_turn != later.per_turn


def test_unknown_provider_is_rejected() -> None:
    with pytest.raises(PromptConfigError):
        load_prompt("nvidia_nim")


def test_model_override() -> None:
    assert load_prompt("openai", model="gpt-4o").settings.model == "gpt-4o"


def test_gemini_model_comes_from_agent_model(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Gemini prompt folder names no model: the chat model is the AGENT_MODEL setting."""
    from app.core import config

    fake = config.Settings(_env_file=None, AGENT_MODEL="gemini-test-model")  # type: ignore[call-arg]
    monkeypatch.setattr(config, "get_settings", lambda: fake)
    assert load_prompt("gemini").settings.model == "gemini-test-model"
    assert load_prompt("gemini", model="other").settings.model == "other"


def test_version_ignores_dynamic_values() -> None:
    bundle = load_prompt("claude")
    version = bundle.version
    bundle.render(NOW, "first hint")
    bundle.render(datetime(2027, 1, 1, tzinfo=IST), "second hint")
    assert bundle.version == version


def test_version_changes_with_static_inputs() -> None:
    bundle = load_prompt("claude")
    assert replace(bundle, template=bundle.template + " ").version != bundle.version
    assert replace(bundle, examples="").version != bundle.version
    assert replace(bundle, persona="other").version != bundle.version
    new_settings = replace(bundle.settings, max_tokens=1)
    assert replace(bundle, settings=new_settings).version != bundle.version


def test_format_now_converts_to_ist() -> None:
    utc_noon = datetime.fromisoformat("2026-11-28T12:00:00+00:00")
    assert format_now(utc_noon) == "Saturday, 28 November 2026, 5:30 PM IST"
