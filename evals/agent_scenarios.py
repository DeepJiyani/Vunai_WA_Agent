"""Scripted agent evals loaded from ``evals/agent/*.yaml``: which tools the model uses.

One user, facts stored before the first message, then turns. Only the user's
messages are scripted; the replies and the tool calls are made live. Example::

    - id: ag-gu-forget-one
      title: Forget one fact, in Gujlish
      language: gu                     # for the report: gu, hi or en
      facts:                           # stored before the first message
        - {text: "Likes cricket", kind: fact}
      turns:
        - user: "cricket vali vaat bhuli ja"
          tools: [forget]              # each must have run and be done in this turn;
                                       # a list inside means one of these is enough
          not_tools: [remember]        # none of these may be asked for
          no_tool: false               # true: no tool may be asked for at all
          claims: true                 # false: skip the "no false claim" check
          says: [[cricket, ક્રિકેટ]]     # the reply has one of these (shown, not gated)
      stored:
        have: [[cricket]]              # as in the memory evals
        lack: [cricket]
        language: en                   # users.language must be this at the end

A turn also takes ``expect`` and ``english`` as in ``evals/scenarios.py``; without
them the reply must be in the script of the message.
"""

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, cast

import yaml

from app.db.repos.memories import KINDS, MemoryKind
from evals.memory_scenarios import Alternatives, _alternatives, _words
from evals.scenarios import ScenarioError, Turn, parse_turn

AGENT_DIR = Path(__file__).parent / "agent"
LANGUAGES = ("gu", "hi", "en")
_NO_DATE = date(2026, 1, 1)  # agent scenarios have no date fields; the helpers take a day


@dataclass(frozen=True)
class SeedFact:
    text: str
    kind: MemoryKind = "fact"
    importance: int = 3


@dataclass(frozen=True)
class AgentTurn:
    turn: Turn
    tools: tuple[Alternatives, ...] = ()  # each: one of these tools is done in the turn
    not_tools: tuple[str, ...] = ()
    no_tool: bool = False
    claims: bool = True
    says: tuple[Alternatives, ...] = ()  # each: the reply has one of these words


@dataclass(frozen=True)
class AgentStored:
    have: tuple[Alternatives, ...] = ()
    lack: tuple[str, ...] = ()
    language: str | None = None


@dataclass(frozen=True)
class AgentScenario:
    id: str
    title: str
    language: str
    facts: tuple[SeedFact, ...]
    turns: tuple[AgentTurn, ...]
    stored: AgentStored


def load_agent_scenarios(directory: Path = AGENT_DIR) -> list[AgentScenario]:
    """Every scenario of the YAML files in ``directory``, sorted by file name."""
    scenarios: list[AgentScenario] = []
    for path in sorted(directory.glob("*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or []
        scenarios.extend(_scenario(item, path.name) for item in raw)
    ids = [scenario.id for scenario in scenarios]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        raise ScenarioError(f"Duplicate scenario ids: {', '.join(sorted(duplicates))}")
    return scenarios


def _scenario(item: dict[str, Any], file_name: str) -> AgentScenario:
    try:
        scenario_id, raw_turns = item["id"], item["turns"]
    except (KeyError, TypeError) as exc:
        raise ScenarioError(f"{file_name}: every scenario needs 'id' and 'turns'") from exc
    where = f"{file_name}:{scenario_id}"
    language = item.get("language")
    if language not in LANGUAGES:
        raise ScenarioError(f"{where}: 'language' must be one of {LANGUAGES}")
    turns: list[AgentTurn] = []
    previous = None
    for raw in raw_turns or ():
        turn = parse_turn(raw, previous, where, english=False, gujarati=False)
        previous = turn.allowed_scripts if turn.allowed_scripts is not None else previous
        tools = tuple(
            tuple(entry) if isinstance(entry, list) else (str(entry),)
            for entry in raw.get("tools") or ()
        )
        turns.append(
            AgentTurn(
                turn,
                tools=tools,
                not_tools=tuple(str(name) for name in raw.get("not_tools") or ()),
                no_tool=bool(raw.get("no_tool", False)),
                claims=bool(raw.get("claims", True)),
                says=_alternatives(raw.get("says"), _NO_DATE),
            )
        )
    if not turns:
        raise ScenarioError(f"{where}: no turns")
    facts = tuple(_fact(raw, where) for raw in item.get("facts") or ())
    stored_raw = item.get("stored") or {}
    unknown = set(stored_raw) - {"have", "lack", "language"}
    if unknown:
        raise ScenarioError(f"{where}: unknown keys in 'stored': {sorted(unknown)}")
    stored = AgentStored(
        have=_alternatives(stored_raw.get("have"), _NO_DATE),
        lack=_words(stored_raw.get("lack"), _NO_DATE),
        language=stored_raw.get("language"),
    )
    return AgentScenario(
        scenario_id, item.get("title", scenario_id), language, facts, tuple(turns), stored
    )


def _fact(raw: dict[str, Any], where: str) -> SeedFact:
    kind = raw.get("kind", "fact")
    if kind not in KINDS or not raw.get("text"):
        raise ScenarioError(f"{where}: a fact needs 'text' and a known 'kind'")
    return SeedFact(str(raw["text"]), cast(MemoryKind, kind), int(raw.get("importance", 3)))
