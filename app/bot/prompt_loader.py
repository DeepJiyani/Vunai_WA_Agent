"""Load, validate and render the per-provider system prompts.

Layout (one self-contained folder per provider)::

    app/bot/prompts/
        _persona.md               shared persona, injected via {persona}
        <provider>/system.md      fixed prompt template for that model
        <provider>/turn.md        per-turn block ({now}, {turn_hint}), sent after it
        <provider>/memory.md      optional: what the bot remembers, sent before turn.md
        <provider>/tools.md       optional: how to use the tools, sent after system.md
        <provider>/examples.md    few-shot examples, injected via {examples}
        <provider>/settings.toml  generation settings (and the model, except for Gemini,
                                  whose model is the AGENT_MODEL setting)

system.md and tools.md must not change between turns, so providers can serve them
from their prompt cache; everything that changes per turn goes in turn.md, which is
sent after them. tools.md is its own file so that the tuned system.md stays as it
is. Only static inputs feed ``PromptBundle.version``; per-request values ({now},
{turn_hint}) are filled in by ``render`` and never change the version.

memory.md is made of paragraphs with a blank line between them, one per kind of
memory. A paragraph whose placeholder has nothing to show is left out, and with
nothing to remember the whole block is.
"""

import hashlib
import json
import tomllib
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.integrations.base import ChatOptions, ReasoningEffort, SystemPrompt

PROMPTS_DIR = Path(__file__).parent / "prompts"
SUPPORTED_PROVIDERS = ("claude", "openai", "gemini")
SYSTEM_PLACEHOLDERS = ("{persona}", "{examples}")
TURN_PLACEHOLDERS = ("{now}", "{turn_hint}")
MEMORY_PLACEHOLDERS = (
    "{profile}",
    "{memories}",
    "{gap}",
    "{previous_summary}",
    "{rolling_summary}",
    "{recent_actions}",
)
ALL_PLACEHOLDERS = SYSTEM_PLACEHOLDERS + TURN_PLACEHOLDERS + MEMORY_PLACEHOLDERS

IST = timezone(timedelta(hours=5, minutes=30), name="IST")


class PromptConfigError(ValueError):
    """Raised when a provider's prompt folder is missing or invalid."""


@dataclass(frozen=True)
class ProviderSettings:
    """Generation settings for one provider, read from its settings.toml."""

    model: str
    max_tokens: int | None = None
    temperature: float | None = None
    reasoning_effort: ReasoningEffort | None = None

    def to_chat_options(self) -> ChatOptions:
        return ChatOptions(
            model=self.model,
            max_tokens=self.max_tokens,
            temperature=self.temperature,
            reasoning_effort=self.reasoning_effort,
        )


@dataclass(frozen=True)
class PromptBundle:
    """Everything needed to build the system prompt for one provider."""

    provider: str
    template: str
    turn_template: str
    examples: str
    persona: str
    settings: ProviderSettings
    memory_template: str = ""  # empty for a provider without memory.md
    tools_text: str = ""  # empty for a provider without tools.md

    @property
    def version(self) -> str:
        """Short hash of the static prompt inputs (templates, examples, persona, settings)."""
        inputs: dict[str, Any] = {
            "provider": self.provider,
            "template": self.template,
            "turn_template": self.turn_template,
            "examples": self.examples,
            "persona": self.persona,
            "settings": asdict(self.settings),
        }
        if self.memory_template:  # a provider without one keeps its version
            inputs["memory_template"] = self.memory_template
        if self.tools_text:
            inputs["tools_text"] = self.tools_text
        payload = json.dumps(inputs, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]

    def render(self, now: datetime, turn_hint: str, memory: str = "") -> SystemPrompt:
        """Return the system prompt: the fixed part, then what changes per turn.

        ``memory`` is the block from ``render_memory``. It goes before this turn's
        block, so the notes for the turn stay at the very end.
        """
        fixed = _fill(
            self.template, {"{persona}": self.persona.strip(), "{examples}": self.examples.strip()}
        )
        if self.tools_text:
            fixed = f"{fixed}\n\n{self.tools_text.strip()}"
        this_turn = _fill(
            self.turn_template,
            {"{now}": format_now(now), "{turn_hint}": turn_hint or "No message yet."},
        )
        per_turn = "\n\n".join(part for part in (memory.strip(), this_turn) if part)
        return SystemPrompt(fixed=fixed, per_turn=per_turn)

    def render_memory(self, values: dict[str, str]) -> str:
        """The memory block with ``values`` filled in, keyed by placeholder.

        A paragraph with a placeholder that has no value is left out. Returns "" if
        no paragraph with a placeholder is left, or the provider has no memory.md.
        """
        kept: list[str] = []
        remembered = False
        for paragraph in self.memory_template.strip().split("\n\n"):
            used = [p for p in MEMORY_PLACEHOLDERS if p in paragraph]
            if any(not values.get(p, "").strip() for p in used):
                continue
            remembered = remembered or bool(used)
            kept.append(_fill(paragraph, {p: values[p].strip() for p in used}))
        return "\n".join(kept) if remembered else ""


def _fill(template: str, values: dict[str, str]) -> str:
    for placeholder, value in values.items():
        template = template.replace(placeholder, value)
    return template.strip()


def format_now(now: datetime) -> str:
    """Format as Indian Standard Time, e.g. 'Saturday, 28 November 2026, 7:45 PM IST
    (2026-11-28 19:45)'. The form in brackets is the one the reminder tools take: the
    model swapped day and month when it wrote it from the words (10 December 2026).
    """
    local = now.astimezone(IST)
    hour = local.strftime("%I").lstrip("0")
    return f"{local:%A, %d %B %Y}, {hour}:{local:%M %p} IST ({local:%Y-%m-%d %H:%M})"


def load_prompt(provider: str, model: str | None = None) -> PromptBundle:
    """Load and validate the prompt folder for ``provider``.

    Args:
        provider: One of SUPPORTED_PROVIDERS.
        model: Optional model id. Without it, the model comes from settings.toml, or
            for Gemini from the AGENT_MODEL setting, so the chat model lives in config.
    """
    if provider not in SUPPORTED_PROVIDERS:
        raise PromptConfigError(
            f"Unknown provider '{provider}'. Choose one of: {', '.join(SUPPORTED_PROVIDERS)}."
        )

    folder = PROMPTS_DIR / provider
    template = _read(folder / "system.md")
    turn_template = _read(folder / "turn.md")
    _check_placeholders(folder / "system.md", template, SYSTEM_PLACEHOLDERS, TURN_PLACEHOLDERS)
    _check_placeholders(folder / "turn.md", turn_template, TURN_PLACEHOLDERS, SYSTEM_PLACEHOLDERS)
    memory_template = ""
    if (folder / "memory.md").is_file():
        memory_template = _read(folder / "memory.md").replace("\r\n", "\n")
        _check_placeholders(
            folder / "memory.md",
            memory_template,
            MEMORY_PLACEHOLDERS,
            SYSTEM_PLACEHOLDERS + TURN_PLACEHOLDERS,
        )

    tools_text = ""
    if (folder / "tools.md").is_file():
        tools_text = _read(folder / "tools.md").replace("\r\n", "\n")
        _check_placeholders(folder / "tools.md", tools_text, (), ALL_PLACEHOLDERS)

    settings = _read_settings(folder / "settings.toml")
    model = model or settings.model or _configured_model(provider)
    if not model:
        raise PromptConfigError(f"No model for '{provider}': pass one or set it in settings.toml")
    settings = replace(settings, model=model)

    return PromptBundle(
        provider=provider,
        template=template,
        turn_template=turn_template,
        examples=_read(folder / "examples.md"),
        persona=_read(PROMPTS_DIR / "_persona.md"),
        settings=settings,
        memory_template=memory_template,
        tools_text=tools_text,
    )


def _check_placeholders(
    path: Path, text: str, required: tuple[str, ...], forbidden: tuple[str, ...]
) -> None:
    missing = [p for p in required if p not in text]
    if missing:
        raise PromptConfigError(f"{path} is missing: {', '.join(missing)}")
    misplaced = [p for p in forbidden if p in text]
    if misplaced:
        raise PromptConfigError(f"{path} must not contain: {', '.join(misplaced)}")


def _read(path: Path) -> str:
    if not path.is_file():
        raise PromptConfigError(f"Missing prompt file: {path}")
    return path.read_text(encoding="utf-8")


def _configured_model(provider: str) -> str:
    """The model from config for providers whose settings.toml names none (Gemini)."""
    if provider != "gemini":
        return ""
    from app.core.config import get_settings  # local: keeps the loader free of config at import

    return get_settings().AGENT_MODEL


def _read_settings(path: Path) -> ProviderSettings:
    try:
        data: dict[str, Any] = {"model": "", **tomllib.loads(_read(path))}
        return ProviderSettings(**data)
    except (tomllib.TOMLDecodeError, TypeError) as exc:
        raise PromptConfigError(f"Invalid settings file {path}: {exc}") from exc
