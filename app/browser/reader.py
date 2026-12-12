"""The page reader (Phase 8): what the browser sub-agent sees of a page.

It starts from Playwright's accessibility snapshot in AI mode
(``aria_snapshot_json(mode="ai")``): the visible accessible tree, iframes included,
where every element carries a reference (``e7``, ``f1e3``) that the ``aria-ref=``
selector finds again. From it the reader makes:

- a numbered list of the things one can click, type into or choose from, at most
  ``MAX_ITEMS``, each with its role, name and state; password fields and buttons that
  would buy, pay or submit are marked as not allowed (``sites.py``);
- a text digest of headings, paragraphs, prices, cells and list items, at most
  ``MAX_TEXT_CHARS``;
- the title and address.

``thin`` says the list is too short to work from; the sub-agent then gets a screenshot.
Everything here is page content, so untrusted: the sub-agent's prompt says so.
"""

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from app.browser.sites import is_secret_field, looks_committing

MAX_ITEMS = 60
MAX_TEXT_CHARS = 6_000
MAX_NAME_CHARS = 80
MAX_OPTIONS = 12
THIN_ITEMS = 5

INTERACTIVE = frozenset(
    {
        "link",
        "button",
        "textbox",
        "searchbox",
        "combobox",
        "listbox",
        "checkbox",
        "radio",
        "switch",
        "slider",
        "spinbutton",
        "tab",
        "menuitem",
        "menuitemcheckbox",
        "menuitemradio",
        "option",
        "treeitem",
    }
)
TYPABLE = frozenset({"textbox", "searchbox", "combobox", "spinbutton"})
_STATES = ("checked", "selected", "expanded", "pressed", "disabled", "required", "invalid")
_TEXT_ROLES = frozenset(
    {"heading", "paragraph", "cell", "gridcell", "columnheader", "rowheader", "listitem", "text"}
)


@dataclass(frozen=True)
class Item:
    """One thing on the page the sub-agent can act on."""

    number: int
    ref: str
    role: str
    name: str
    value: str = ""
    placeholder: str = ""
    url: str = ""
    states: tuple[str, ...] = ()
    options: tuple[str, ...] = ()
    blocked: str = ""  # why acting on it is not allowed, if it is not

    def line(self) -> str:
        parts = [f"[{self.number}] {self.role}"]
        if self.name:
            parts.append(f'"{self.name}"')
        if self.value:
            parts.append(f"= {self.value}")
        if self.placeholder and not self.value:
            parts.append(f"(placeholder: {self.placeholder})")
        if self.url:
            parts.append(f"-> {self.url}")
        if self.options:
            parts.append("options: " + ", ".join(self.options))
        if self.states:
            parts.append(" ".join(f"[{s}]" for s in self.states))
        if self.blocked:
            parts.append(f"(not allowed: {self.blocked})")
        return " ".join(parts)


@dataclass(frozen=True)
class PageView:
    url: str
    title: str
    items: tuple[Item, ...]
    text: str
    more_items: int = 0
    refs: dict[int, str] = field(default_factory=dict)

    @property
    def thin(self) -> bool:
        return len(self.items) < THIN_ITEMS

    def item(self, number: int) -> Item | None:
        for item in self.items:
            if item.number == number:
                return item
        return None

    def render(self) -> str:
        lines = [f"Address: {self.url}", f"Title: {self.title}", "", "Things to act on:"]
        lines += [item.line() for item in self.items] or ["(none found)"]
        if self.more_items:
            lines.append(f"... and {self.more_items} more further down: scroll to see them.")
        lines += ["", "Text on the page:", self.text or "(no text found)"]
        return "\n".join(lines)


def build_view(tree: Any, *, url: str, title: str) -> PageView:
    """A page view from ``aria_snapshot_json(mode="ai")`` of the page's body."""
    items: list[Item] = []
    more = 0
    texts: list[str] = []
    text_chars = 0

    def add_text(line: str) -> None:
        nonlocal text_chars
        line = _clean(line, 300)
        if not line or (texts and texts[-1] == line) or text_chars >= MAX_TEXT_CHARS:
            return
        texts.append(line)
        text_chars += len(line) + 1

    for node in _walk(tree):
        if isinstance(node, str):
            add_text(node)
            continue
        role = str(node.get("role") or "")
        if _is_actionable(node, role):
            if len(items) >= MAX_ITEMS:
                more += 1
                continue
            items.append(_item(len(items) + 1, node, role))
            continue
        if role == "heading":
            add_text("# " + _clean(node.get("name") or node.get("text") or "", 300))
        elif role in _TEXT_ROLES:
            add_text(str(node.get("text") or node.get("name") or ""))
        elif node.get("text"):
            add_text(str(node["text"]))

    text = "\n".join(texts)
    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS] + "…"
    return PageView(
        url=url,
        title=_clean(title, 200),
        items=tuple(items),
        text=text,
        more_items=more,
        refs={item.number: item.ref for item in items},
    )


def _walk(tree: Any) -> Iterator[Any]:
    """Every node in document order. The children of an actionable node are not
    visited (its name already says what it holds), except the options of a list."""
    stack: list[Any] = list(reversed(tree if isinstance(tree, list) else [tree]))
    while stack:
        node = stack.pop()
        yield node
        if not isinstance(node, dict):
            continue
        role = str(node.get("role") or "")
        if _is_actionable(node, role):
            continue
        children = node.get("children") or []
        stack.extend(reversed(children))


def _is_actionable(node: dict[str, Any], role: str) -> bool:
    if not node.get("ref"):
        return False
    if role in INTERACTIVE:
        return True
    # Clickable boxes without a role (a div with an onclick), when they say something.
    return node.get("cursor") == "pointer" and bool(node.get("name") or node.get("text"))


def _item(number: int, node: dict[str, Any], role: str) -> Item:
    name = _clean(node.get("name") or "", MAX_NAME_CHARS)
    if not name and role not in TYPABLE:
        name = _clean(_inner_text(node), MAX_NAME_CHARS)
    value = _clean(str(node.get("text") or ""), MAX_NAME_CHARS) if role in TYPABLE else ""
    placeholder = _clean(str(node.get("placeholder") or ""), MAX_NAME_CHARS)
    options: tuple[str, ...] = ()
    if role in ("combobox", "listbox"):
        choices = [c for c in node.get("children") or [] if isinstance(c, dict)]
        options = tuple(
            _clean(c.get("name") or "", 40) for c in choices if c.get("role") == "option"
        )[:MAX_OPTIONS]
        selected = [c for c in choices if c.get("selected")]
        if selected and not value:
            value = _clean(selected[0].get("name") or "", MAX_NAME_CHARS)
    states = tuple(s for s in _STATES if node.get(s) is True)
    blocked = ""
    if role in TYPABLE and is_secret_field({"label": name, "placeholder": placeholder}):
        blocked = "password or payment field"
    elif role != "textbox" and looks_committing(name):
        blocked = "it may buy, pay, book, submit or sign in"
    return Item(
        number=number,
        ref=str(node["ref"]),
        role="clickable" if role not in INTERACTIVE else role,
        name=name,
        value=value,
        placeholder=placeholder,
        url=_clean(str(node.get("url") or ""), 120),
        states=states,
        options=options,
        blocked=blocked,
    )


def _inner_text(node: dict[str, Any]) -> str:
    parts: list[str] = []
    for child in _walk(node.get("children") or []):
        if isinstance(child, str):
            parts.append(child)
        elif isinstance(child, dict) and (child.get("text") or child.get("name")):
            parts.append(str(child.get("text") or child.get("name")))
        if sum(len(p) for p in parts) > MAX_NAME_CHARS:
            break
    if node.get("text"):
        parts.insert(0, str(node["text"]))
    return " ".join(parts)


def _clean(text: Any, limit: int) -> str:
    line = " ".join(str(text).split())
    return line if len(line) <= limit else line[: limit - 1] + "…"
