"""Scripted eval conversations loaded from ``evals/conversations/*.yaml``.

Each scenario lists only the *user* turns; bot turns are generated live, so later
turns test real context handling. Example::

    - id: guj-native-tired
      title: Gujarati script, tired after work
      tags: [gujarati, native]
      now: "2026-11-28T19:30:00+05:30"    # optional, fixed clock for the run
      turns:
        - user: "આજે બહુ થાકી ગયો"
        - user: "ok"
          note: "must stay in Gujarati script"
        - user: "kal shu karish?"
          expect: latin                     # optional override

Turns in scenarios tagged ``english`` (without ``hindi``/``gujarati``), or marked
``english: true``, must be answered in plain English. Gujarati turns (Gujarati script,
or any turn of a scenario tagged only ``gujarati``) must not use Hindi words. Mark
``ask: true`` on a request that lacks key details: the reply must ask for them.

``expect`` defaults to the script of the user's message (the mirror rule). For
messages too short to show a language ("ok", emoji) it inherits the previous
expectation, which is exactly LANG-05. Use ``expect: any`` to skip the script check.
"""

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import yaml

from app.bot.language import Script, detect_script

CONVERSATIONS_DIR = Path(__file__).parent / "conversations"
DEFAULT_NOW = "2026-11-28T19:30:00+05:30"  # a Saturday evening in India
DEFAULT_MAX_CHARS = 450

_EXPECT_VALUES = {"gujarati", "devanagari", "latin", "any"}


@dataclass(frozen=True)
class Turn:
    """One user message plus what the reply is expected to look like."""

    user: str
    allowed_scripts: tuple[Script, ...] | None  # None = don't check the script
    short_message: bool  # too short to signal a language (LANG-05 territory)
    note: str = ""
    english_only: bool = False  # reply must not contain romanized Hindi/Gujarati
    gujarati: bool = False  # reply must not contain Hindi words
    must_ask: bool = False  # details are missing, so the reply must ask for them


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    turns: tuple[Turn, ...]
    tags: tuple[str, ...] = ()
    now: datetime = field(default_factory=lambda: datetime.fromisoformat(DEFAULT_NOW))
    max_chars: int = DEFAULT_MAX_CHARS


class ScenarioError(ValueError):
    """Raised when a scenario file is malformed."""


def load_scenarios(directory: Path = CONVERSATIONS_DIR) -> list[Scenario]:
    """Load every scenario from the YAML files in ``directory``, sorted by file name."""
    scenarios: list[Scenario] = []
    for path in sorted(directory.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
        scenarios.extend(_parse_scenario(item, path) for item in raw)

    ids = [s.id for s in scenarios]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        raise ScenarioError(f"Duplicate scenario ids: {', '.join(sorted(duplicates))}")
    return scenarios


def _parse_scenario(item: dict, path: Path) -> Scenario:
    try:
        scenario_id = item["id"]
        raw_turns = item["turns"]
    except (KeyError, TypeError) as exc:
        raise ScenarioError(f"{path.name}: every scenario needs 'id' and 'turns'") from exc

    turns: list[Turn] = []
    previous: tuple[Script, ...] | None = None
    tags = tuple(item.get("tags", ()))
    # A scenario tagged only with English as its language expects English throughout.
    english = "english" in tags and not {"hindi", "gujarati"} & set(tags)
    gujarati = "gujarati" in tags and not {"hindi", "english"} & set(tags)
    for raw in raw_turns:
        turn = _parse_turn(raw, previous, f"{path.name}:{scenario_id}", english, gujarati)
        turns.append(turn)
        previous = turn.allowed_scripts if turn.allowed_scripts is not None else previous

    return Scenario(
        id=scenario_id,
        title=item.get("title", scenario_id),
        turns=tuple(turns),
        tags=tags,
        now=datetime.fromisoformat(item.get("now", DEFAULT_NOW)),
        max_chars=item.get("max_chars", DEFAULT_MAX_CHARS),
    )


def _parse_turn(
    raw: dict, previous: tuple[Script, ...] | None, where: str, english: bool, gujarati: bool
) -> Turn:
    user = str(raw.get("user", "")).strip()
    if not user:
        raise ScenarioError(f"{where}: turn without 'user' text")

    info = detect_script(user)
    expect = raw.get("expect")
    if expect is not None and expect not in _EXPECT_VALUES:
        raise ScenarioError(f"{where}: invalid expect '{expect}'")

    if expect == "any":
        allowed = None
    elif expect:
        allowed = (expect,)
    elif info.confident:
        allowed = info.scripts_present
    else:
        allowed = previous

    return Turn(
        user=user,
        allowed_scripts=allowed,
        short_message=not info.confident,
        note=str(raw.get("note", "")),
        english_only=bool(raw.get("english", english)),
        gujarati=bool(raw.get("gujarati", gujarati or allowed == ("gujarati",))),
        must_ask=bool(raw.get("ask", False)),
    )
