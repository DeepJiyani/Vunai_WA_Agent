"""What the user actually said about the time, checked before a reminder is set.

The time-phrase evals of 10 December 2026 showed the model choosing an hour the user
never gave ("saanje Raj ne phone karvanu yaad apavje" became 8 PM, "5 baje" became
5 AM) although its instructions said to ask. So ``set_reminder`` also takes ``heard``,
the words of the user's message that give the time, and code checks them:

- they must be in the user's message (word for word, case aside);
- they must hold a number (a digit or a number word), or "noon" / "midnight";
- an hour from 1 to 12 needs a part of the day (am, pm, morning, savare, raat...),
  unless the time is counted from now ("in 2 hours", "2 kalak pachhi") or written on
  the 24-hour clock;
- "today" with a date that is not today means the time has passed: ask.

Any of these refuses the call, and the model asks the user. No language parsing is done
beyond these word lists: the model still works out the date and time.
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import date

_NUMBER_WORDS = {
    # English
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven",
    "twelve", "half", "quarter", "noon", "midnight", "a", "an",
    # Hindi and Gujarati, romanised
    "ek", "do", "teen", "char", "chaar", "paanch", "panch", "chhe", "chha", "chhah", "saat",
    "sat", "aath", "ath", "nau", "nav", "das", "dus", "gyarah", "agiyar", "barah", "bar",
    "be", "tran", "aadha", "aadhe", "aadhi", "adha", "adhe", "addha", "adadha", "adhi",
    "sava", "savva", "dedh", "dodh", "dhai", "adhi", "adhai",
    # Devanagari
    "एक", "दो", "तीन", "चार", "पांच", "पाँच", "छह", "छः", "सात", "आठ", "नौ", "दस", "ग्यारह",
    "बारह", "आधा", "आधे", "सवा", "डेढ़", "ढाई",
    # Gujarati
    "એક", "બે", "ત્રણ", "ચાર", "પાંચ", "છ", "સાત", "આઠ", "નવ", "દસ", "અગિયાર", "બાર",
    "અડધા", "અડધો", "અડધી", "સવા", "દોઢ", "અઢી",
}  # fmt: skip
_PART_OF_DAY = (
    "am", "pm", "a.m", "p.m", "morning", "afternoon", "evening", "night", "tonight", "noon",
    "midnight", "savare", "savar", "sawar", "sawaare", "bapore", "bapor", "saanje", "sanje",
    "saanj", "sanj", "raate", "raat", "ratre", "raatre", "subah", "subha", "dopahar",
    "dopehar", "shaam", "sham", "सुबह", "दोपहर", "शाम", "रात", "सवेरे", "સવારે", "સવાર",
    "બપોરે", "બપોર", "સાંજે", "સાંજ", "રાત્રે", "રાતે", "રાત",
)  # fmt: skip
# Units of a time counted from now, or of an interval ("every 8 hours"): with these an
# hour needs no part of the day.
_FROM_NOW = (
    "minute", "minutes", "min", "mins", "hour", "hours", "hr", "hrs", "kalak", "kalaak",
    "ghanta", "ghante", "ghanto", "ghanton", "minit", "minute", "कलाक", "घंटे", "घंटा",
    "घंटों", "मिनट", "કલાક", "કલાકે", "કલાકમાં", "મિનિટ", "મિનિટમાં",
)  # fmt: skip
_TODAY = ("today", "tonight", "aaje", "aaj", "aje", "आज", "આજે", "આજ")
_DIGITS = str.maketrans("०१२३४५६७८९૦૧૨૩૪૫૬૭૮૯", "01234567890123456789")
# Words are split at spaces and punctuation only: \w would split Gujarati and Hindi
# words at their vowel signs.
_WORD = re.compile(r"[^\s,!?;'\"()\[\]{}।॥]+")


@dataclass(frozen=True)
class Unclear:
    code: str
    detail: str


def _words(text: str) -> list[str]:
    folded = unicodedata.normalize("NFC", text).casefold().translate(_DIGITS)
    return [w.strip(".:") or w for w in _WORD.findall(folded)]


def _has(words: list[str], vocabulary: tuple[str, ...] | set[str]) -> bool:
    return any(w in vocabulary or w.rstrip("e") in vocabulary for w in words)


def unclear(heard: str, user_text: str, *, local_date: date, today: date) -> Unclear | None:
    """Why ``heard`` does not give a time the reminder may be set at; None if it does."""
    words = _words(heard)
    if not words:
        return Unclear(
            "time_not_heard", "Pass in 'heard' the words of the user that give the time."
        )
    if user_text.strip():
        said = set(_words(user_text))
        if any(w not in said for w in words):
            return Unclear(
                "time_not_heard",
                "'heard' must be copied word for word from the user's message.",
            )
    joined = " ".join(words)
    numbers = [int(n) for n in re.findall(r"\d+", joined)]
    if not numbers and not _has(words, _NUMBER_WORDS - {"a", "an"}):
        if not (_has(words, _NUMBER_WORDS) and _has(words, _FROM_NOW)):
            return Unclear(
                "hour_missing",
                "The user gave no hour. Nothing was set; ask them at what time.",
            )
    clock_24 = bool(re.search(r"\b(0\d|1[3-9]|2[0-3]):[0-5]\d\b", joined))
    if not _has(words, _PART_OF_DAY) and not _has(words, _FROM_NOW) and not clock_24:
        hours = [n for n in numbers if 1 <= n <= 12]
        if hours or _has(words, _NUMBER_WORDS - {"noon", "midnight", "a", "an"}):
            return Unclear(
                "am_or_pm",
                "The hour could be morning or evening and the user did not say which. "
                "Nothing was set; ask them.",
            )
    if _has(words, _TODAY) and local_date != today:
        return Unclear(
            "passed_today",
            "The user said today, and that time has passed today. Nothing was set; ask "
            "them whether they mean tomorrow.",
        )
    return None
