"""Long numbers never go into the memory: not into a fact, a summary or the running notes.

A password, PIN, OTP, card, bank or ID number is six or more digits in a row, or
digits in groups ("4111 1111 1111 1111") that are eleven or more together. A date
with a time next to it stays below that. Gujarati and Devanagari digits count too.
"""

import re

REMOVED = "[number removed]"
MIN_DIGIT_RUN = 6
MIN_GROUPED_DIGITS = 11

_NUMBER = re.compile(r"\d+(?:[ .\-]\d+)*")
_SEPARATOR = re.compile(r"[ .\-]")


def _is_long(number: str) -> bool:
    groups = _SEPARATOR.split(number)
    if max(len(group) for group in groups) >= MIN_DIGIT_RUN:
        return True
    return sum(len(group) for group in groups) >= MIN_GROUPED_DIGITS


def remove_long_numbers(text: str) -> str:
    """``text`` with every long number replaced by ``REMOVED``."""
    return _NUMBER.sub(lambda m: REMOVED if _is_long(m.group()) else m.group(), text)


def has_long_number(text: str) -> bool:
    return remove_long_numbers(text) != text
