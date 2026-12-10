"""Unit tests for prompt loading, rendering and versioning."""

import hashlib
import shutil
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

from app.bot import prompt_loader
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
    assert format_now(utc_noon) == "Saturday, 28 November 2026, 5:30 PM IST (2026-11-28 17:30)"


# --- the memory block (U8) -------------------------------------------------------------

MEMORY = {
    "{profile}": "- Name is Meera",
    "{memories}": "- Sister lives in Rajkot",
    "{gap}": "3 hours",
    "{previous_summary}": "Talked about the exam.",
    "{rolling_summary}": "Earlier: the trip.",
}


def test_memory_md_is_optional() -> None:
    assert load_prompt("gemini").memory_template
    for provider in ("claude", "openai"):
        bundle = load_prompt(provider)
        assert bundle.memory_template == ""
        assert bundle.render_memory(MEMORY) == ""


def test_the_memory_block_comes_before_this_turn_and_leaves_the_fixed_part_alone() -> None:
    bundle = load_prompt("gemini")
    block = bundle.render_memory(MEMORY)
    plain = bundle.render(NOW, "HINT-TEXT")
    with_memory = bundle.render(NOW, "HINT-TEXT", memory=block)

    assert with_memory.fixed == plain.fixed  # byte for byte: the provider's cache still hits
    assert with_memory.per_turn.startswith("WHAT YOU REMEMBER")
    assert with_memory.per_turn.endswith(plain.per_turn)  # the notes for the turn stay last
    assert with_memory.per_turn.index("Sister lives in Rajkot") < with_memory.per_turn.index(
        "THIS TURN"
    )
    assert bundle.render(NOW, "HINT-TEXT", memory="").per_turn == plain.per_turn


def test_a_memory_paragraph_without_a_value_is_left_out() -> None:
    bundle = load_prompt("gemini")
    full = bundle.render_memory(MEMORY)
    assert "{" not in full and "" not in full.splitlines()  # no placeholders, no blank lines
    assert "Previous conversation, 3 hours ago: Talked about the exam." in full

    only_profile = bundle.render_memory({"{profile}": "- Name is Meera"})
    assert only_profile.splitlines()[0] == "WHAT YOU REMEMBER"
    assert only_profile.splitlines()[-2:] == ["About them:", "- Name is Meera"]
    assert "May matter now" not in only_profile and "Previous conversation" not in only_profile

    no_gap = {**MEMORY, "{gap}": ""}
    assert "Previous conversation" not in bundle.render_memory(no_gap)
    assert bundle.render_memory({}) == ""
    assert bundle.render_memory({"{profile}": "   "}) == ""


def test_the_version_changes_with_memory_md() -> None:
    gemini = load_prompt("gemini")
    assert replace(gemini, memory_template=gemini.memory_template + " ").version != gemini.version
    assert replace(gemini, memory_template="").version != gemini.version


# --- the tools section (U9) ------------------------------------------------------------

# The tuned Gemini system.md as the Phase 2 gate measured it (D5: Phase 3 adds tools.md
# beside it and leaves it as it is).
GEMINI_SYSTEM_SHA256 = "c75a904e6128f4b4f0c00f1687c2cc5ca51185edc8de4b8302e00c47a39209f9"


def test_the_gemini_system_md_is_unchanged() -> None:
    data = (prompt_loader.PROMPTS_DIR / "gemini" / "system.md").read_bytes()
    assert hashlib.sha256(data).hexdigest() == GEMINI_SYSTEM_SHA256


def test_tools_md_ends_the_fixed_part() -> None:
    bundle = load_prompt("gemini", model="m")
    fixed = bundle.render(NOW, "HINT").fixed
    assert bundle.tools_text.startswith("YOUR TOOLS")
    assert fixed.endswith(bundle.tools_text.strip())
    assert fixed.index("EXAMPLES") < fixed.index("YOUR TOOLS")
    assert "YOUR TOOLS" not in bundle.render(NOW, "HINT").per_turn


def test_the_version_changes_with_tools_md() -> None:
    gemini = load_prompt("gemini", model="m")
    assert replace(gemini, tools_text=gemini.tools_text + " ").version != gemini.version
    assert replace(gemini, tools_text="").version != gemini.version


def test_only_gemini_has_tools_md() -> None:
    for provider in ("claude", "openai"):
        bundle = load_prompt(provider)
        assert bundle.tools_text == ""
        assert "YOUR TOOLS" not in bundle.render(NOW, "HINT").text


def test_tools_md_takes_no_placeholders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shutil.copytree(prompt_loader.PROMPTS_DIR, tmp_path / "prompts")
    tools = tmp_path / "prompts" / "gemini" / "tools.md"
    tools.write_text(tools.read_text(encoding="utf-8") + "\n{now}\n", "utf-8")
    monkeypatch.setattr(prompt_loader, "PROMPTS_DIR", tmp_path / "prompts")
    with pytest.raises(PromptConfigError, match="now"):
        load_prompt("gemini", model="m")


def test_memory_md_must_have_every_placeholder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shutil.copytree(prompt_loader.PROMPTS_DIR, tmp_path / "prompts")
    memory = tmp_path / "prompts" / "gemini" / "memory.md"
    memory.write_text(memory.read_text(encoding="utf-8").replace("{gap}", "some time"), "utf-8")
    monkeypatch.setattr(prompt_loader, "PROMPTS_DIR", tmp_path / "prompts")
    with pytest.raises(PromptConfigError, match="gap"):
        load_prompt("gemini", model="m")
