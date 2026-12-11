"""Lasting facts about a user, picked by the utility model from one session.

The model sees only what the user wrote, never the bot's replies, so the bot cannot
come to believe its own words. It may add a fact or replace one it was shown; it can
never delete. Whatever it answers, code checks every fact before it is stored
(``check_changes``): a fact that breaks a rule is dropped and the rest is kept.
"""

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, cast

from app.core.logging import get_logger
from app.db.repos.memories import KINDS, Memory, MemoryKind
from app.integrations.base import BaseAIClient
from app.memory.json_call import UnusableAnswer, ask_json_value
from app.memory.numbers import has_long_number, names_a_secret
from app.memory.summarizer import written_date

logger = get_logger("memory.extractor")

EXTRACT_PROMPT = (Path(__file__).parent / "prompts" / "extract.md").read_text("utf-8").strip()
EXTRACT_MAX_OUTPUT_TOKENS = 1_500
MAX_NEW_FACTS = 8  # per session
MAX_FACT_CHARS = 200
MAX_FACTS_PER_USER = 300
NO_FACTS = "(none)"
# Starts the digest line of a ``forget`` call; the facts that follow, split by "; ",
# are never learned again from the same conversation.
FORGOT_PREFIX = "Forgot at the user's request: "

Action = Literal["add", "replace"]
ACTIONS: tuple[Action, ...] = ("add", "replace")

# Written by hand, not from a Pydantic model: nested models become "$ref", which a
# model's JSON mode may not follow.
FACTS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": list(ACTIONS)},
                    "replaces": {
                        "type": "integer",
                        "description": "Number of the stored fact, only for replace",
                    },
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "text": {"type": "string"},
                    "importance": {"type": "integer", "minimum": 1, "maximum": 5},
                },
                "required": ["action", "kind", "text", "importance"],
            },
        }
    },
    "required": ["facts"],
}

# A fact is a note in English about the user ("Likes पनीर बटर मसाला"): it starts in
# English, and only names and things may be in another script. One that starts in
# another script, or that speaks as the user ("I", "hu", "maru"), is the user's
# message copied.
_STARTS_IN_LATIN = re.compile(r"[^\W\d_]", re.UNICODE)
_FIRST_PERSON = frozenset(
    {
        "i", "i'm", "im", "my", "me", "mine", "myself",
        "hu", "hun", "chhu", "chu", "maru", "mari", "maro", "mara", "mane",
        "hoon", "mera", "meri", "mere", "mujhe",
    }
)  # fmt: skip
_LATIN_WORD = re.compile(r"[a-z']+")


@dataclass(frozen=True)
class FactChange:
    """One checked change to a user's facts."""

    action: Action
    memory_id: int | None  # the stored fact to change; set for "replace"
    kind: MemoryKind
    text: str
    importance: int


@dataclass(frozen=True)
class Said:
    """One message of the user, with its time where the user lives."""

    at: datetime
    text: str


def is_english_note(text: str) -> bool:
    """Whether a fact is written as a note in English about the user, with names
    or things in their own script, rather than as the user's own words."""
    first_letter = _STARTS_IN_LATIN.search(text)
    if first_letter is None or not first_letter.group().isascii():
        return False
    return not set(_LATIN_WORD.findall(text.casefold())) & _FIRST_PERSON


def fact_key(text: str) -> str:
    """Two facts with the same key are the same fact (spaces and case aside)."""
    return " ".join(text.split()).casefold()


def forgotten_facts(actions: Sequence[str]) -> list[str]:
    """The facts the user had deleted, from the digests of a session's agent runs."""
    found: list[str] = []
    for line in (line for digest in actions for line in digest.splitlines()):
        if line.startswith(FORGOT_PREFIX):
            found += [fact for fact in line[len(FORGOT_PREFIX) :].split("; ") if fact.strip()]
    return found


def check_changes(
    answer: object, existing: Sequence[Memory], forgotten: Sequence[str] = ()
) -> tuple[list[FactChange], Counter[str]]:
    """The changes in the model's answer that may be stored, and why others were dropped.

    ``existing`` are the user's stored facts in the order the model saw them, numbered
    from 1. ``forgotten`` are facts the user had deleted in this conversation: they are
    never stored again.

    Raises:
        UnusableAnswer: the answer has no list of facts at all.
    """
    items = answer.get("facts") if isinstance(answer, dict) else None
    if not isinstance(items, list):
        raise UnusableAnswer("utility", "no list of facts")

    changes: list[FactChange] = []
    dropped: Counter[str] = Counter()
    deleted = {fact_key(text) for text in forgotten}
    stored = {fact_key(memory.text): memory for memory in existing}
    taken: set[str] = set()  # the texts of the changes accepted so far
    replaced: set[int] = set()
    room = MAX_FACTS_PER_USER - len(existing)
    added = 0

    for item in items:
        if not isinstance(item, dict):
            dropped["not an object"] += 1
            continue
        action, kind, importance = item.get("action"), item.get("kind"), item.get("importance")
        text = " ".join(item["text"].split()) if isinstance(item.get("text"), str) else ""
        target: Memory | None = None
        if action not in ACTIONS:
            reason = "unknown action"
        elif kind not in KINDS:
            reason = "unknown kind"
        elif type(importance) is not int or not 1 <= importance <= 5:
            reason = "importance out of range"
        elif not text:
            reason = "no text"
        elif len(text) > MAX_FACT_CHARS:
            reason = "too long"
        elif has_long_number(text):
            reason = "long number"
        elif names_a_secret(text):
            reason = "a secret"
        elif not is_english_note(text):
            reason = "not an English note"
        elif fact_key(text) in deleted:
            reason = "the user had it forgotten"
        else:
            reason, target = _place(item, text, existing, stored, taken, replaced)
            if reason is None and action == "add":
                if added >= MAX_NEW_FACTS:
                    reason = "too many new facts"
                elif added >= room:
                    reason = "memory is full"
        if reason is not None:
            dropped[reason] += 1
            continue
        if target is None:
            added += 1
        else:
            replaced.add(target.id)
        taken.add(fact_key(text))
        changes.append(
            FactChange(
                action=cast(Action, action),
                memory_id=target.id if target else None,
                kind=cast(MemoryKind, kind),
                text=text,
                importance=cast(int, importance),
            )
        )
    return changes, dropped


def _place(
    item: dict[str, Any],
    text: str,
    existing: Sequence[Memory],
    stored: dict[str, Memory],
    taken: set[str],
    replaced: set[int],
) -> tuple[str | None, Memory | None]:
    """Why a well-formed change cannot be stored (None if it can), and the fact it replaces."""
    same_as = stored.get(fact_key(text))
    if fact_key(text) in taken:
        return "duplicate", None
    if item["action"] == "add":
        return ("duplicate" if same_as else None), None
    number = item.get("replaces")
    if type(number) is not int or not 1 <= number <= len(existing):
        return "a fact it was not shown", None
    target = existing[number - 1]
    if target.id in replaced:
        return "replaced twice", None
    if same_as is not None and same_as.id != target.id:
        return "duplicate", None
    unchanged = (
        same_as is not None
        and item["kind"] == target.kind
        and item["importance"] == target.importance
    )
    return ("duplicate" if unchanged else None), target


def material(said: Sequence[Said], existing: Sequence[Memory], actions: Sequence[str] = ()) -> str:
    """What the extractor reads: the stored facts with small numbers, what the
    assistant's tools did with the facts at the user's request (if anything), then the
    user's messages with the time of each. No reply of the bot is in it."""
    facts = [
        f"{number}. [{memory.kind}, importance {memory.importance}] {memory.text}"
        for number, memory in enumerate(existing, start=1)
    ]
    done = [line for digest in actions for line in digest.splitlines() if line.strip()]
    lines = [f"[{written_date(one.at.date())}, {one.at:%H:%M}] {one.text}" for one in said]
    parts = ["FACTS ALREADY STORED", *(facts or [NO_FACTS]), ""]
    if done:
        parts += ["WHAT THE ASSISTANT DID AT THE USER'S REQUEST", *done, ""]
    return "\n".join([*parts, "THE USER'S MESSAGES", *lines])


async def extract_facts(
    client: BaseAIClient,
    *,
    model: str,
    said: Sequence[Said],
    existing: Sequence[Memory],
    actions: Sequence[str] = (),
) -> list[FactChange]:
    """The checked changes to a user's facts after one session.

    ``actions`` are the digests of the session's agent runs: a fact the user had
    forgotten there is never stored again.

    Raises:
        UnusableAnswer: the answer was not usable JSON.
        IntegrationError: the call itself failed.
    """
    answer = await ask_json_value(
        client,
        model=model,
        instructions=EXTRACT_PROMPT,
        material=material(said, existing, actions),
        schema=FACTS_SCHEMA,
        max_tokens=EXTRACT_MAX_OUTPUT_TOKENS,
    )
    changes, dropped = check_changes(answer, existing, forgotten_facts(actions))
    if dropped:
        logger.warning("Facts dropped by the checks: %s", dict(dropped))
    return changes
