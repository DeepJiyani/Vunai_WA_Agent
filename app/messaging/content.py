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
MAX_ROWS = 10  # Meta's limit for the rows of a list message
MAX_ROW_TITLE = 24
MAX_ROW_DESCRIPTION = 72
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
class ListRow:
    """One choice of a list message: ``id`` comes back with the choice."""

    id: str
    title: str
    description: str = ""

    def __post_init__(self) -> None:
        if not 1 <= len(self.title) <= MAX_ROW_TITLE:
            raise ValueError(f"a list row title has 1 to {MAX_ROW_TITLE} characters")
        if len(self.description) > MAX_ROW_DESCRIPTION:
            raise ValueError(f"a list row description has at most {MAX_ROW_DESCRIPTION}")


@dataclass(frozen=True)
class ListMenu:
    """A list message (Phase 6): the button that opens it, and up to ten rows."""

    button: str
    rows: tuple[ListRow, ...]

    def __post_init__(self) -> None:
        if not 1 <= len(self.rows) <= MAX_ROWS:
            raise ValueError(f"a list has 1 to {MAX_ROWS} rows")
        if not 1 <= len(self.button) <= MAX_BUTTON_TITLE:
            raise ValueError(f"a list button has 1 to {MAX_BUTTON_TITLE} characters")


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
    menu: ListMenu | None = None

    def __post_init__(self) -> None:
        if len(self.buttons) > MAX_BUTTONS:
            raise ValueError(f"at most {MAX_BUTTONS} reply buttons")
        if self.buttons and self.menu is not None:
            raise ValueError("a message has buttons or a list, not both")

    def to_json(self) -> dict[str, Any]:
        data: dict[str, Any] = {}
        if self.buttons:
            data["buttons"] = [{"id": b.id, "title": b.title} for b in self.buttons]
        if self.menu is not None:
            data["menu"] = {
                "button": self.menu.button,
                "rows": [
                    {"id": r.id, "title": r.title, "description": r.description}
                    for r in self.menu.rows
                ],
            }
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
        menu = data.get("menu")
        return cls(
            menu=ListMenu(
                menu["button"],
                tuple(ListRow(r["id"], r["title"], r.get("description", "")) for r in menu["rows"]),
            )
            if menu
            else None,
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
