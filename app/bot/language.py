"""Cheap, deterministic script detection used as a *hint* for the language model.

The model decides the actual language (romanized Gujarati vs Hindi vs English is
something it handles far better than rules). This module only answers: which
writing system did the user use, and is the message long enough to trust that?
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

Script = Literal["gujarati", "devanagari", "arabic", "latin", "mixed", "none"]

# Messages with fewer letters than this ("ok", "hmm", "haa", emoji only) are
# too short to signal a language switch.
MIN_CONFIDENT_LETTERS = 4
# A second script counts as "mixed" when it makes up at least this share of letters.
MIXED_SHARE = 0.2
# Arabic script (Urdu, Arabic, Persian): the main blocks, then the presentation forms.
_ARABIC_RANGES = (
    (0x0600, 0x06FF),
    (0x0750, 0x077F),
    (0x08A0, 0x08FF),
    (0xFB50, 0xFDFF),
    (0xFE70, 0xFEFF),
)

_SCRIPT_LABELS: dict[Script, str] = {
    "gujarati": "Gujarati script",
    "devanagari": "Devanagari script (usually Hindi)",
    "arabic": "Arabic script (usually Urdu)",
    "latin": "English letters",
    "mixed": "a mix of scripts",
    "none": "emoji or symbols only",
}


@dataclass(frozen=True)
class ScriptInfo:
    """Writing system of one message."""

    script: Script
    letters: int
    confident: bool
    scripts_present: tuple[Script, ...] = ()


def _char_script(char: str) -> Script | None:
    code = ord(char)
    if 0x0A80 <= code <= 0x0AFF:
        return "gujarati"
    if 0x0900 <= code <= 0x097F:
        return "devanagari"
    if char.isalpha() and any(low <= code <= high for low, high in _ARABIC_RANGES):
        return "arabic"
    if char.isascii() and char.isalpha():
        return "latin"
    return None


def _count_scripts(text: str) -> dict[Script, int]:
    counts: dict[Script, int] = {}
    for char in text:
        char_script = _char_script(char)
        if char_script:
            counts[char_script] = counts.get(char_script, 0) + 1
    return counts


def script_shares(text: str) -> dict[Script, float]:
    """Fraction of letters in each script, e.g. {"gujarati": 0.9, "latin": 0.1}."""
    counts = _count_scripts(text)
    letters = sum(counts.values())
    return {script: n / letters for script, n in counts.items()} if letters else {}


def detect_script(text: str) -> ScriptInfo:
    """Classify the writing system of ``text``."""
    counts = _count_scripts(text)
    letters = sum(counts.values())
    if letters == 0:
        return ScriptInfo(script="none", letters=0, confident=False)

    present: list[Script] = sorted(counts, key=counts.__getitem__, reverse=True)
    significant: list[Script] = [s for s in present if counts[s] / letters >= MIXED_SHARE]
    script: Script = "mixed" if len(significant) > 1 else present[0]
    return ScriptInfo(
        script=script,
        letters=letters,
        confident=letters >= MIN_CONFIDENT_LETTERS,
        scripts_present=tuple(significant) if script == "mixed" else (script,),
    )


def _confident_hint(info: ScriptInfo) -> str:
    """Hint for a message long enough to trust its script."""
    if info.script == "gujarati":
        return "The user's latest message is in Gujarati script. Reply in Gujarati script."
    if info.script == "devanagari":
        return (
            "The user's latest message is in Devanagari script (usually Hindi). "
            "Reply in Devanagari script, in the same language."
        )
    if info.script == "arabic":
        return (
            "The user's latest message is in Arabic script (usually Urdu). "
            "Reply in the same script and language."
        )
    if info.script == "mixed":
        labels = " and ".join(_SCRIPT_LABELS[s] for s in info.scripts_present)
        return f"The user's latest message mixes {labels}. Mirror the same mix naturally."
    return (
        "The user's latest message is in English letters. It may be English, or Gujarati/Hindi "
        "typed in English letters: work out which from the words and the conversation, then "
        "reply in English letters in that same language and mix (plain English gets plain "
        "English). "
        "Do not switch to Gujarati or Devanagari script."
    )


def build_language_hint(user_messages: Iterable[str]) -> str:
    """Build a one-paragraph script hint from the user's messages (oldest first).

    The latest message decides, unless it is too short to trust; then the last
    confident message decides, so "ok" or an emoji never flips the language.
    """
    infos = [detect_script(text) for text in user_messages]
    if not infos:
        return ""

    latest = infos[-1]
    if latest.confident:
        return _confident_hint(latest)

    previous = next((info for info in reversed(infos[:-1]) if info.confident), None)
    hint = (
        f"The user's latest message is too short to show a language "
        f"({_SCRIPT_LABELS[latest.script]}). Keep the language and script of the conversation."
    )
    if previous:
        hint += (
            f" Their last clear message was in {_SCRIPT_LABELS[previous.script]}: reply in the "
            "same language and script as that message (if it was English, reply in English)."
        )
    return hint


def is_unexpected_arabic(reply: str, user_messages: Iterable[str]) -> bool:
    """Whether ``reply`` is in Arabic script although the user never wrote in it.

    Small models sometimes answer Hindi in Urdu script. For these users a wrong
    script is the worst language error, so such a reply must not be sent.
    """
    if script_shares(reply).get("arabic", 0.0) < MIXED_SHARE:
        return False
    return not any("arabic" in script_shares(text) for text in user_messages)
