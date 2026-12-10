"""What a message carries besides its text: reply buttons, and a template for when
the 24-hour window is closed.

Stored with the draft in ``outbound_messages.content``; the outbox decides at send
time which form goes out (``app/messaging/outbound.py``).
"""

import re
from dataclasses import dataclass, field
from typing import Any

MAX_BUTTONS = 3  # Meta's limit for reply buttons
MAX_BUTTON_TITLE = 20  # characters
MAX_BUTTON_ID = 256
MAX_BODY = 1024  # characters of an interactive message's body
MAX_PARAM = 200  # our own cap for a template parameter
_SPACES = re.compile(r"\s+")


@dataclass(frozen=True)
class Button:
    """A reply button: ``id`` comes back with the press, ``title`` is shown."""

    id: str
    title: str

    def __post_init__(self) -> None:
        if not 1 <= len(self.title) <= MAX_BUTTON_TITLE:
            raise ValueError(f"a button title has 1 to {MAX_BUTTON_TITLE} characters")
        if not 1 <= len(self.id) <= MAX_BUTTON_ID:
            raise ValueError(f"a button ID has 1 to {MAX_BUTTON_ID} characters")


@dataclass(frozen=True)
class Template:
    """An approved template: its name, language code, body parameters in order, and
    the payloads of its quick-reply buttons in order (they come back with a tap)."""

    name: str
    language: str
    params: tuple[str, ...] = ()
    quick_replies: tuple[str, ...] = ()


@dataclass(frozen=True)
class Content:
    buttons: tuple[Button, ...] = field(default=())
    template: Template | None = None

    def __post_init__(self) -> None:
        if len(self.buttons) > MAX_BUTTONS:
            raise ValueError(f"at most {MAX_BUTTONS} reply buttons")

    def to_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if self.buttons:
            data["buttons"] = [{"id": b.id, "title": b.title} for b in self.buttons]
        if self.template is not None:
            data["template"] = {
                "name": self.template.name,
                "language": self.template.language,
                "params": list(self.template.params),
                "quick_replies": list(self.template.quick_replies),
            }
        return data

    @classmethod
    def from_json(cls, data: dict[str, Any] | None) -> "Content":
        if not data:
            return cls()
        template = data.get("template")
        return cls(
            buttons=tuple(Button(b["id"], b["title"]) for b in data.get("buttons", ())),
            template=Template(
                name=template["name"],
                language=template["language"],
                params=tuple(template.get("params", ())),
                quick_replies=tuple(template.get("quick_replies", ())),
            )
            if template
            else None,
        )


def template_param(text: str) -> str:
    """A text as a template parameter: Meta refuses new lines, tabs and runs of spaces,
    so it becomes one line, and it is kept short."""
    flat = _SPACES.sub(" ", text).strip()
    return flat if len(flat) <= MAX_PARAM else f"{flat[: MAX_PARAM - 1].rstrip()}…"
