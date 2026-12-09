"""The number check: times, amounts and IDs in a reply must come from somewhere.

After a run used a tool, every time ("9:05", "9 pm"), amount ("₹1,500", "200
rupees") and ID ("#42", a number of five or more digits) in the model's reply must
appear in what the tools returned, in the user's messages or in what the bot
remembers. A model that rounds a time or makes up an amount is caught here, not by the
user. Gujarati and Devanagari digits count as digits.

Times are compared on a 12-hour clock: "21:05" and "9:05" are the same time, so a
reply that leaves out "pm" is not an error.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

_DIGITS = str.maketrans("૦૧૨૩૪૫૬૭૮૯०१२३४५६७८९", "01234567890123456789")

_TIME = re.compile(
    r"(?<![\d:])(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)(?![a-z])"
    r"|(?<![\d:.])(\d{1,2}):(\d{2})(?![\d:])",
    re.IGNORECASE,
)
_NUMBER = r"\d[\d,]*(?:\.\d+)?"
_AMOUNT = re.compile(
    rf"(?:₹|\brs\.?|\binr)\s*({_NUMBER})"
    rf"|({_NUMBER})\s*(?:rupees?\b|rupiya\b|रुपये|रुपए|रूपये|રૂપિયા)",
    re.IGNORECASE,
)
_ID = re.compile(r"(?:#|\bid\s*:?\s*)(\d+)\b|(?<![\d,.])(\d{5,})(?![\d,.])", re.IGNORECASE)
_ANY_NUMBER = re.compile(_NUMBER)

Kind = Literal["time", "amount", "id"]


@dataclass(frozen=True)
class Value:
    kind: Kind
    key: str  # what is compared: "9:05" for a time, the plain number otherwise
    text: str  # as the reply wrote it


def ascii_digits(text: str) -> str:
    return text.translate(_DIGITS)


def _number_key(number: str) -> str:
    plain = number.replace(",", "")
    if "." in plain:
        plain = plain.rstrip("0").rstrip(".")
    return plain.lstrip("0") or "0"


def _time_key(hour: str, minute: str | None) -> str | None:
    h, m = int(hour), int(minute or 0)
    if h > 24 or m > 59:
        return None
    return f"{h % 12}:{m:02d}"


def values_in(text: str) -> list[Value]:
    """The times, amounts and IDs in ``text``, in order."""
    text = ascii_digits(text)
    found: list[Value] = []
    taken: list[tuple[int, int]] = []
    for match in _TIME.finditer(text):
        if match.group(3):
            key = _time_key(match.group(1), match.group(2))
        else:
            key = _time_key(match.group(4), match.group(5))
        if key is not None:
            found.append(Value("time", key, match.group().strip()))
            taken.append(match.span())
    patterns: tuple[tuple[Kind, re.Pattern[str]], ...] = (("amount", _AMOUNT), ("id", _ID))
    for kind, pattern in patterns:
        for match in pattern.finditer(text):
            start, end = match.span()
            if any(start < t_end and t_start < end for t_start, t_end in taken):
                continue
            number = match.group(1) or match.group(2)
            found.append(Value(kind, _number_key(number), match.group().strip()))
            taken.append(match.span())
    return found


def _known(sources: Iterable[str]) -> tuple[set[str], set[str]]:
    """The times and the plain numbers that ``sources`` mention."""
    times: set[str] = set()
    numbers: set[str] = set()
    for source in sources:
        source = ascii_digits(source)
        times |= {value.key for value in values_in(source) if value.kind == "time"}
        numbers |= {_number_key(number) for number in _ANY_NUMBER.findall(source)}
    return times, numbers


def unsupported(reply: str, sources: Iterable[str]) -> list[Value]:
    """The times, amounts and IDs of ``reply`` that no source gives."""
    times, numbers = _known(sources)
    return [
        value
        for value in values_in(reply)
        if (value.key not in times if value.kind == "time" else value.key not in numbers)
    ]
