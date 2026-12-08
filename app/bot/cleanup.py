"""Turn a model reply into text that is safe to send on WhatsApp.

WhatsApp shows markdown as raw symbols, so headings, bold, bullets, tables and code
fences are removed. Leaked reasoning is removed too, and a reply over WhatsApp's
length limit is cut at the last sentence end. ``MARKDOWN`` and ``REASONING_LEAK``
find the same problems for the eval checks (they also flag numbered lists, which are
kept here: the numbers carry meaning).
"""

import re

MAX_REPLY_CHARS = 4096  # WhatsApp's limit for the body of a text message

MARKDOWN = re.compile(r"(^\s*(#{1,6}\s|[-*•]\s|\d+[.)]\s))|\*\*|^\s*\|.*\|\s*$", re.MULTILINE)
REASONING_LEAK = re.compile(
    r"<\s*/?\s*(thinking|analysis|reasoning)|^\s*(analysis|reasoning|thought|translation|note)\s*:",
    re.IGNORECASE | re.MULTILINE,
)

# A tagged reasoning block, up to its closing tag or, if it never closes, the end.
_REASONING_BLOCK = re.compile(
    r"<\s*(thinking|analysis|reasoning)\s*>.*?(<\s*/\s*\1\s*>|\Z)", re.IGNORECASE | re.DOTALL
)
_REASONING_TAG = re.compile(r"<\s*/?\s*(thinking|analysis|reasoning)\s*>", re.IGNORECASE)
# Whole lines to drop, with their line break.
_REASONING_LINE = re.compile(
    r"^[ \t]*(analysis|reasoning|thought|translation|note)[ \t]*:.*$\n?",
    re.IGNORECASE | re.MULTILINE,
)
_CODE_FENCE = re.compile(r"^[ \t]*```.*$\n?", re.MULTILINE)
_TABLE_RULE = re.compile(r"^[ \t]*\|?[ \t:|-]*-[ \t:|-]*$\n?", re.MULTILINE)  # |---|:--:| or ---
_TABLE_ROW = re.compile(r"^[ \t]*\|(.*)\|[ \t]*$", re.MULTILINE)
_HEADING = re.compile(r"^[ \t]*#{1,6}[ \t]+", re.MULTILINE)
_BULLET = re.compile(r"^[ \t]*[-*•][ \t]+", re.MULTILINE)
_BOLD = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
_BLANK_LINES = re.compile(r"\n{3,}")
_SENTENCE_END = re.compile(r"[.!?।](?=\s)")


def clean_reply(text: str, max_chars: int = MAX_REPLY_CHARS) -> str:
    """The reply as plain text within ``max_chars``; empty if nothing usable is left."""
    text = _REASONING_BLOCK.sub("", text)
    text = _REASONING_TAG.sub("", text)
    text = _REASONING_LINE.sub("", text)
    text = _CODE_FENCE.sub("", text)
    text = _TABLE_RULE.sub("", text)
    text = _TABLE_ROW.sub(_table_row_as_text, text)
    text = _HEADING.sub("", text)
    text = _BULLET.sub("", text)
    text = _BOLD.sub(r"\1", text).replace("**", "")
    text = "\n".join(line.rstrip() for line in text.splitlines())
    text = _BLANK_LINES.sub("\n\n", text).strip()
    return _fit(text, max_chars)


def _table_row_as_text(match: re.Match[str]) -> str:
    cells = (cell.strip() for cell in match.group(1).split("|"))
    return ", ".join(cell for cell in cells if cell)


def _fit(text: str, max_chars: int) -> str:
    """Cut at the last sentence end within the limit, else at the last space."""
    if len(text) <= max_chars:
        return text
    head = text[: max_chars + 1]  # one more, so a sentence end at the limit is seen
    ends = [m.end() for m in _SENTENCE_END.finditer(head) if m.end() <= max_chars]
    if ends and ends[-1] >= max_chars // 2:
        return text[: ends[-1]]
    space = head.rfind(" ", 0, max_chars)
    return text[:space].rstrip() if space > 0 else text[:max_chars]
