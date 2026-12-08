"""A local estimate of how many tokens Gemini counts for a text.

No Gemini tokenizer runs locally, and a count call on every turn would add a network
round trip to every reply. So the context budget is kept with this estimate. It works
by script: a word costs a fixed part plus a part for each of its letters, and the
rates differ for English letters, Gujarati and Devanagari.

The rates are on the safe side: the estimate is not below Gemini's own count for any
text in ``tests/fixtures/token_counts.json`` (the eval messages and bot replies, with
Gemini's count for each). ``scripts/calibrate_tokens.py`` makes that fixture and
shows how far the estimate is above the real count.

What that costs: Gujarati script and romanized text come out about 1.2 to 1.4 times
the real count. Plain English comes out up to 2.2 times it, because an English word
is usually one token while a romanized Gujarati or Hindi word of the same length is
two or three, and a count by script cannot tell them apart.
"""

import math
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class WordRate:
    per_word: float
    per_letter: float


PER_TEXT = 1.0  # Gemini counts one token more than the pieces of a text
LATIN = WordRate(per_word=0.5, per_letter=0.3)
GUJARATI = WordRate(per_word=1.0, per_letter=0.33)
DEVANAGARI = WordRate(per_word=0.2, per_letter=0.4)
DIGIT = 1.3
PUNCTUATION = 1.0  # any other ASCII character
OTHER_LETTER = 1.0  # scripts that were not measured (Arabic and the rest)
SYMBOL = 3.0  # emoji and other symbols

# A word in one of the three measured scripts, a run of spaces, or one other character.
_PIECE = re.compile(r"[A-Za-z]+|[઀-૿]+|[ऀ-ॿ]+|\s+|.", re.DOTALL)


def _piece_cost(piece: str) -> float:
    first = piece[0]
    if first.isspace():
        return 0.0
    if first.isascii():
        if first.isalpha():
            return LATIN.per_word + LATIN.per_letter * len(piece)
        return DIGIT if first.isdigit() else PUNCTUATION
    if "઀" <= first <= "૿":
        return GUJARATI.per_word + GUJARATI.per_letter * len(piece)
    if "ऀ" <= first <= "ॿ":
        return DEVANAGARI.per_word + DEVANAGARI.per_letter * len(piece)
    return OTHER_LETTER if first.isalpha() else SYMBOL


def estimate_tokens(text: str) -> int:
    """Tokens Gemini would count for ``text``, estimated on the safe side. 0 for no text."""
    if not text:
        return 0
    return math.ceil(PER_TEXT + sum(_piece_cost(m.group()) for m in _PIECE.finditer(text)))
