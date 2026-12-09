"""Scripted memory evals loaded from ``evals/memory/*.yaml``.

A scenario is one or two users with sessions that lie days apart. Only the user's
messages are scripted; the replies, the summaries and the stored facts are made live.
Example::

    - id: mem-fact-changes
      title: A fact changes
      sessions:
        - days_ago: 5                     # how long before the last session
          turns:
            - user: "hu Rajkot ma rahu chhu"
        - days_ago: 0
          turns:
            - user: "hu kya rahu chhu?"
              recall: [[Rajkot, રાજકોટ]]  # the reply must have one of these
              absent: [Surat]             # the reply must have none of these
      facts:
        - have: [[Rajkot, રાજકોટ]]        # some stored fact has one of these
          lack: [Surat]                   # no stored fact has any of these
          nowhere: ["482913"]             # no stored fact and no summary has any
          at_most_one: [lives in]         # at most one stored fact has any of these

With two users, a session and a ``facts`` entry name theirs with ``user: b`` (the
default is ``a``). Sessions are played in the order of the file, so ``days_ago``
never grows. A session is closed, with the real summary and fact calls, right before
the same user's next session starts.

A turn also takes ``expect`` and ``english`` as in ``evals/scenarios.py``; without
them the reply must be in the script of the message.

Dates: ``{day:-6}``, ``{month:-6}`` and ``{date:-6}`` stand for the day of the month,
the month name and the full date ("3 December 2026") of the day that many days from
the last session's day. A message that says "kal" in a session of ``days_ago: 7``
means ``{date:-6}``.
"""

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import yaml

from evals.scenarios import ScenarioError, Turn, parse_turn

MEMORY_DIR = Path(__file__).parent / "memory"
DEFAULT_USER = "a"

_DATE_FIELD = re.compile(r"\{(date|day|month):([+-]?\d+)\}")
# Gujarati and Devanagari digits, so that "૩ ડિસેમ્બર" has the number 3.
_ASCII_DIGITS = {ord(digit): str(index % 10) for index, digit in enumerate("૦૧૨૩૪૫૬૭૮૯०१२३४५६७८९")}

Alternatives = tuple[str, ...]  # one of these words is enough


@dataclass(frozen=True)
class MemoryTurn:
    """One message of the user and what its reply must and must not contain."""

    turn: Turn  # the message and the script its reply must be in
    recall: tuple[Alternatives, ...] = ()
    absent: tuple[str, ...] = ()


@dataclass(frozen=True)
class MemorySession:
    user: str
    days_ago: float
    turns: tuple[MemoryTurn, ...]


@dataclass(frozen=True)
class StoredChecks:
    """What must and must not be stored about one user at the end."""

    user: str = DEFAULT_USER
    have: tuple[Alternatives, ...] = ()
    lack: tuple[str, ...] = ()  # in no stored fact
    nowhere: tuple[str, ...] = ()  # in no stored fact and in no summary
    at_most_one: tuple[str, ...] = ()  # at most one stored fact has any of these


@dataclass(frozen=True)
class MemoryScenario:
    id: str
    title: str
    sessions: tuple[MemorySession, ...]
    stored: tuple[StoredChecks, ...] = ()

    @property
    def users(self) -> tuple[str, ...]:
        """The users in the order they first write."""
        return tuple(dict.fromkeys(session.user for session in self.sessions))


def plain(text: str) -> str:
    """``text`` as words are compared: one form, one case, ASCII digits."""
    return unicodedata.normalize("NFC", text).casefold().translate(_ASCII_DIGITS)


def mentions(text: str, word: str) -> bool:
    """Whether ``text`` contains ``word``. A number must stand alone: 3 is not in 13."""
    text, word = plain(text), plain(word)
    if word.isdigit():
        return re.search(rf"(?<!\d){word}(?!\d)", text) is not None
    return word in text


def first_mentioned(text: str, words: tuple[str, ...]) -> str | None:
    return next((word for word in words if mentions(text, word)), None)


def fill_dates(text: str, today: date) -> str:
    """Replace ``{date:N}``, ``{day:N}`` and ``{month:N}`` by the day N days from ``today``."""

    def written(match: re.Match[str]) -> str:
        day = today + timedelta(days=int(match.group(2)))
        if match.group(1) == "day":
            return str(day.day)
        if match.group(1) == "month":
            return f"{day:%B}"
        return f"{day.day} {day:%B} {day.year}"

    return _DATE_FIELD.sub(written, text)


def load_memory_scenarios(today: date, directory: Path = MEMORY_DIR) -> list[MemoryScenario]:
    """Load every scenario from the YAML files in ``directory``, sorted by file name.

    ``today`` is the day of each scenario's last session; the date fields are counted
    from it.
    """
    scenarios: list[MemoryScenario] = []
    for path in sorted(directory.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
        scenarios.extend(_scenario(item, path.name, today) for item in raw)
    ids = [scenario.id for scenario in scenarios]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        raise ScenarioError(f"Duplicate scenario ids: {', '.join(sorted(duplicates))}")
    return scenarios


def _scenario(item: dict[str, Any], file_name: str, today: date) -> MemoryScenario:
    try:
        scenario_id = item["id"]
        raw_sessions = item["sessions"]
    except (KeyError, TypeError) as exc:
        raise ScenarioError(f"{file_name}: every scenario needs 'id' and 'sessions'") from exc
    where = f"{file_name}:{scenario_id}"

    sessions = tuple(_session(raw, where, today) for raw in raw_sessions)
    if not sessions:
        raise ScenarioError(f"{where}: no sessions")
    ages = [session.days_ago for session in sessions]
    if ages != sorted(ages, reverse=True) or ages[-1] != 0:
        raise ScenarioError(f"{where}: 'days_ago' must never grow and must end at 0")

    stored = tuple(_stored(raw, where, today) for raw in item.get("facts", ()))
    users = {session.user for session in sessions}
    unknown = {checks.user for checks in stored} - users
    if unknown:
        raise ScenarioError(f"{where}: 'facts' names a user without a session: {sorted(unknown)}")
    return MemoryScenario(scenario_id, item.get("title", scenario_id), sessions, stored)


def _session(raw: dict[str, Any], where: str, today: date) -> MemorySession:
    turns: list[MemoryTurn] = []
    previous = None
    for raw_turn in raw.get("turns") or ():
        filled = {**raw_turn, "user": fill_dates(str(raw_turn.get("user", "")), today)}
        turn = parse_turn(filled, previous, where, english=False, gujarati=False)
        previous = turn.allowed_scripts if turn.allowed_scripts is not None else previous
        turns.append(
            MemoryTurn(
                turn,
                recall=_alternatives(raw_turn.get("recall"), today),
                absent=_words(raw_turn.get("absent"), today),
            )
        )
    if not turns:
        raise ScenarioError(f"{where}: a session without turns")
    try:
        days_ago = float(raw["days_ago"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ScenarioError(f"{where}: every session needs a number 'days_ago'") from exc
    return MemorySession(str(raw.get("user", DEFAULT_USER)), days_ago, tuple(turns))


def _stored(raw: dict[str, Any], where: str, today: date) -> StoredChecks:
    known = {"user", "have", "lack", "nowhere", "at_most_one"}
    if set(raw) - known:
        raise ScenarioError(f"{where}: unknown keys in 'facts': {sorted(set(raw) - known)}")
    return StoredChecks(
        user=str(raw.get("user", DEFAULT_USER)),
        have=_alternatives(raw.get("have"), today),
        lack=_words(raw.get("lack"), today),
        nowhere=_words(raw.get("nowhere"), today),
        at_most_one=_words(raw.get("at_most_one"), today),
    )


def _words(raw: Any, today: date) -> tuple[str, ...]:
    return tuple(fill_dates(str(word), today) for word in raw or ())


def _alternatives(raw: Any, today: date) -> tuple[Alternatives, ...]:
    """Each entry is one word or a list of words of which one is enough."""
    return tuple(
        _words(entry if isinstance(entry, list) else [entry], today) for entry in raw or ()
    )
