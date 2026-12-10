"""Turning a fetched page into the plain text the model reads.

For HTML we keep the main text (the article, not the menus and footers) with
trafilatura, and fall back to a plain dump of the visible text when it finds nothing.
Scripts, styles and HTML comments never reach the output.

What this cannot do is tell text a reader sees from text that is only hidden by
styling (white on white, a zero-size font, ``display: none`` set from a stylesheet).
Such text comes through like any other, so a page can still carry instructions
aimed at the model. That is why page text always goes through the content firewall
and is treated as data, never as instructions.
"""

import codecs
import re
import warnings
from html.parser import HTMLParser

with warnings.catch_warnings():
    # trafilatura's HTTP helpers import urllib3, which warns about optional SOCKS
    # support we never use (we fetch pages ourselves).
    warnings.simplefilter("ignore")
    import trafilatura

HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})

_CHARSET = re.compile(r"charset\s*=\s*[\"']?([A-Za-z0-9._:-]+)", re.IGNORECASE)
_META_CHARSET = re.compile(rb"<meta[^>]+charset\s*=\s*[\"']?([A-Za-z0-9._:-]+)", re.IGNORECASE)
_SPACES = re.compile(r"[ \t\f\v ​]+")
_SKIPPED_TAGS = frozenset({"script", "style", "noscript", "template"})
_BLOCK_TAGS = frozenset(
    {"p", "div", "br", "li", "ul", "ol", "tr", "table", "section", "article", "header"}
    | {"footer", "nav", "aside", "main", "blockquote", "pre", "hr", "title"}
    | {"h1", "h2", "h3", "h4", "h5", "h6", "dt", "dd", "figcaption"}
)


def extract_text(body: bytes, content_type: str, *, max_chars: int) -> tuple[str, bool]:
    """The readable text of a page and whether it was cut to ``max_chars``."""
    media_type = content_type.split(";", 1)[0].strip().lower()
    is_html = media_type in HTML_TYPES
    decoded = body.decode(_charset(body, content_type, is_html), errors="replace")
    text = _html_text(decoded) if is_html else decoded
    return _cap(_tidy(text), max_chars)


def _charset(body: bytes, content_type: str, is_html: bool) -> str:
    """The charset the server named, else one the page names in a meta tag, else UTF-8."""
    named = _CHARSET.search(content_type)
    if named is None and is_html:
        meta = _META_CHARSET.search(body[:4096])
        candidate = meta.group(1).decode("ascii") if meta else None
    else:
        candidate = named.group(1) if named else None
    if candidate:
        try:
            return codecs.lookup(candidate).name
        except LookupError:
            pass
    return "utf-8"


def _html_text(html: str) -> str:
    try:
        main = trafilatura.extract(
            html, include_comments=False, include_tables=True, favor_recall=True
        )
    except Exception:  # a page trafilatura cannot parse: use the simple dump
        main = None
    if main and main.strip():
        return main
    return _visible_text(html)


class _TextDump(HTMLParser):
    """Collects text outside script, style, noscript and template; comments are dropped."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIPPED_TAGS:
            self._skipping += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIPPED_TAGS:
            self._skipping = max(0, self._skipping - 1)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self.parts.append(data)


def _visible_text(html: str) -> str:
    parser = _TextDump()
    parser.feed(html)
    parser.close()
    return "".join(parser.parts)


def _tidy(text: str) -> str:
    """Single spaces inside lines, no empty lines in a row, no blank start or end."""
    lines = [_SPACES.sub(" ", line).strip() for line in text.splitlines()]
    kept: list[str] = []
    for line in lines:
        if line or (kept and kept[-1]):
            kept.append(line)
    return "\n".join(kept).strip()


def _cap(text: str, max_chars: int) -> tuple[str, bool]:
    """At most ``max_chars`` characters, cut at a space when one is near the end."""
    if len(text) <= max_chars:
        return text, False
    cut = text[:max_chars]
    space = max(cut.rfind(" "), cut.rfind("\n"))
    if space > max_chars * 0.8:
        cut = cut[:space]
    return cut.rstrip(), True
