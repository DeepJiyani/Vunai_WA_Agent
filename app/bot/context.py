"""What the model sees for one turn: recent history, what the bot remembers, and
this turn's notes.

The whole input of one chat call has a token budget. The fixed prompt and the notes
for the turn have their share, each kind of memory has a limit, and the recent
messages get the rest: the newest first, until the budget is full. Tokens are
estimated on the safe side (``app.bot.tokens``), so the real input stays below the
budget.
"""

import dataclasses
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.bot.prompt_loader import PromptBundle
from app.bot.tokens import estimate_tokens
from app.bot.turn_hint import build_turn_hint
from app.db.repos.messages import COMMAND_TYPE, HistoryMessage
from app.integrations.base import ChatMessage

# The parts of the budget, in tokens. Gemini counts the fixed prompt (system.md with
# the persona and the examples, then tools.md) as 4,211 (measured on 12 December 2026,
# Phase 8; it was 4,083 in Phase 7, 3,719 in Phase 6 and 3,342 in Phase 5).
FIXED_PROMPT_TOKENS = 4_300
# The thirty-eight tool declarations: about 6,215 tokens as Gemini counts them (12
# December 2026, Phase 8: the thirty-seven of Phase 7 were 5,890, browse adds about 325;
# the twenty-three of Phase 6 were 3,938), on every call that declares them. Their
# results during a run get a share of their own, with room for two web results; one
# result may use at most ``MAX_TOOL_RESULT_TOKENS`` (app/agent/loop.py).
TOOL_DECLARATIONS_TOKENS = 6_300
TOOL_RESULTS_TOKENS = 1_300
TURN_NOTES_TOKENS = 250
PROFILE_TOKENS = 300
MEMORIES_TOKENS = 400
PREVIOUS_SUMMARY_TOKENS = 250
ROLLING_SUMMARY_TOKENS = 350
RECENT_ACTIONS_TOKENS = 200  # what the agent's tools did earlier in the session
RECENT_RUNS = 3  # the latest agent runs of the session whose digests are shown
CUT_MARK = "…"

# How a message the bot cannot read yet appears in the history.
PLACEHOLDERS = {
    "image": "[photo]",
    "video": "[video]",
    "audio": "[voice message]",
    "document": "[document]",
    "sticker": "[sticker]",
    "location": "[location]",
    "contacts": "[contact card]",
    "unsupported": "[a message type you cannot read]",
}
# Reactions, system notices and commands that code handled (STOP, YES, ...) are
# never part of the conversation.
SILENT_TYPES = frozenset({"reaction", "system", "request_welcome", COMMAND_TYPE})
QUOTE_CHARS = 300


def message_text(type: str, text: str | None) -> str | None:
    """A user's message as the model reads it; None if it is not part of the chat."""
    if type in SILENT_TYPES:
        return None
    label = PLACEHOLDERS.get(type)
    if label is None:
        return text or None
    return f"{label} {text}" if text else label


def build_history(
    rows: Sequence[HistoryMessage], answering: Collection[int] = ()
) -> list[ChatMessage]:
    """Rows from the messages table (oldest first) as alternating chat turns.

    Messages in a row from the same side are merged, so a burst is one user turn, and
    the history starts with a user turn. The messages being answered now (their IDs
    are in ``answering``) come last: a reply that was written while they arrived
    answered the ones before them.
    """
    earlier = [row for row in rows if row.id not in answering]
    current = [row for row in rows if row.id in answering]
    turns: list[ChatMessage] = []
    for row in earlier + current:
        text = message_text(row.type, row.text) if row.role == "user" else row.text
        if not text:
            continue
        if turns and turns[-1].role == row.role:
            turns[-1] = ChatMessage(row.role, f"{turns[-1].content}\n{text}")
        else:
            turns.append(ChatMessage(row.role, text))
    while turns and turns[0].role == "assistant":
        turns.pop(0)
    return turns


def _age(delay: timedelta) -> str:
    minutes = round(delay.total_seconds() / 60)
    if minutes < 90:
        return f"{minutes} minutes"
    hours = round(minutes / 60)
    if hours < 36:
        return f"{hours} hours"
    return f"{round(hours / 24)} days"


def delay_note(now: datetime, sent_at: datetime, late_minutes: int) -> str | None:
    """A note for a message that waited long for its reply (the PC was off or asleep)."""
    delay = now - sent_at
    if delay < timedelta(minutes=late_minutes):
        return None
    return (
        f"The user's latest message was sent about {_age(delay)} ago and is only being "
        "answered now. Acknowledge the delay in a few words, and answer as of now."
    )


def quoted_note(quoted: str) -> str:
    text = quoted if len(quoted) <= QUOTE_CHARS else f"{quoted[:QUOTE_CHARS]}…"
    return f'The user\'s latest message is a reply to this earlier message: "{text}".'


def turn_notes(
    history: Sequence[ChatMessage], latest_text: str, extra_notes: Sequence[str | None] = ()
) -> str:
    """This turn's notes: the script and question hints, then any extras.

    ``latest_text`` is what the user typed in this turn, without placeholders, so that
    "[photo]" never decides the reply's script.
    """
    notes = [build_turn_hint(history[:-1], latest_text), *extra_notes]
    return " ".join(note for note in notes if note)


@dataclass(frozen=True)
class MemoryView:
    """What the bot remembers that may go into one prompt, most important first."""

    profile: Sequence[str] = ()  # lasting facts about the user and their preferences
    memories: Sequence[str] = ()  # other facts that fit the message being answered
    previous_summary: str | None = None  # of the last closed session
    previous_ended_at: datetime | None = None
    rolling_summary: str | None = None  # the older turns of the session that is open
    recent_actions: Sequence[str] = ()  # digests of the session's latest runs, oldest first


@dataclass(frozen=True)
class BuiltContext:
    """The parts of one chat call that change with the conversation."""

    history: list[ChatMessage]
    memory_block: str  # "" when there is nothing to remember
    estimated_tokens: int  # the whole input, on the safe side
    left_out_ids: list[int]  # messages that did not fit: the signal for a fold


def build_context(
    rows: Sequence[HistoryMessage],
    answering: Collection[int],
    memory: MemoryView,
    bundle: PromptBundle,
    *,
    budget: int,
    now: datetime,
) -> BuiltContext:
    """Fit the memory block and the recent messages into ``budget`` tokens.

    ``rows`` are the messages that are not summarised yet, oldest first. The newest
    are kept until the budget is full. The messages being answered (``answering``)
    go in first; if they alone are too long, they are cut from their start.
    """
    block = memory_block(memory, bundle, now)
    used = FIXED_PROMPT_TOKENS + TURN_NOTES_TOKENS + estimate_tokens(block)
    if bundle.tools_text:  # the tools are declared, and their results come back
        used += TOOL_DECLARATIONS_TOKENS + TOOL_RESULTS_TOKENS
    kept, tokens = _fit(rows, answering, max(budget - used, 0))
    kept_ids = {row.id for row in kept}
    left_out = [row.id for row in rows if row.id not in kept_ids and row_text(row)]
    return BuiltContext(build_history(kept, answering), block, used + tokens, left_out)


def memory_block(memory: MemoryView, bundle: PromptBundle, now: datetime) -> str:
    """The "what you remember" block with each part inside its limit; "" if all are empty."""
    summary = _shorten(memory.previous_summary, PREVIOUS_SUMMARY_TOKENS)
    ended = memory.previous_ended_at
    return bundle.render_memory(
        {
            "{profile}": _listed(memory.profile, PROFILE_TOKENS),
            "{memories}": _listed(memory.memories, MEMORIES_TOKENS),
            "{gap}": _age(now - ended) if ended and summary else "",
            "{previous_summary}": summary if ended else "",
            "{rolling_summary}": _shorten(memory.rolling_summary, ROLLING_SUMMARY_TOKENS),
            "{recent_actions}": _newest_listed(memory.recent_actions, RECENT_ACTIONS_TOKENS),
        }
    )


def _newest_listed(digests: Sequence[str], limit: int) -> str:
    """The lines of the digests, oldest first, keeping the newest that fit."""
    lines = [line for digest in digests for line in digest.splitlines() if line.strip()]
    kept = _listed(list(reversed(lines)), limit).splitlines()
    return "\n".join(reversed(kept))


def _fact_line(fact: str) -> str:
    return f"- {fact.strip()}"


def facts_fit(facts: Sequence[str], limit: int) -> bool:
    """Whether all of ``facts`` go into a part of the memory block of ``limit`` tokens."""
    return sum(estimate_tokens(_fact_line(fact)) for fact in facts) <= limit


def _listed(facts: Sequence[str], limit: int) -> str:
    """One fact a line, in the given order, leaving out the ones that no longer fit."""
    lines: list[str] = []
    used = 0
    for fact in facts:
        line = _fact_line(fact)
        cost = estimate_tokens(line)
        if used + cost <= limit:
            lines.append(line)
            used += cost
    return "\n".join(lines)


def _shorten(text: str | None, limit: int) -> str:
    """``text`` cut at a word so that it costs at most ``limit`` tokens."""
    words = (text or "").split()
    shortened = " ".join(words)
    while words and estimate_tokens(shortened) > limit:
        words = words[: len(words) * 9 // 10]
        shortened = f"{' '.join(words)} {CUT_MARK}"
    return shortened if words else ""


def row_text(row: HistoryMessage) -> str | None:
    """A row as the model reads it; None if it is not part of the chat."""
    return message_text(row.type, row.text) if row.role == "user" else row.text or None


def _fit(
    rows: Sequence[HistoryMessage], answering: Collection[int], budget: int
) -> tuple[list[HistoryMessage], int]:
    """The newest rows that fit ``budget``, oldest first, and what they cost.

    The messages being answered go in before any earlier ones, each group from its
    newest message back. The first message that does not fit ends it, so the history
    has no holes.
    """
    kept: list[HistoryMessage] = []
    used = 0
    newest_first = [row for row in reversed(rows) if row.id in answering]
    newest_first += [row for row in reversed(rows) if row.id not in answering]
    for row in newest_first:
        text = row_text(row)
        if not text:
            continue
        cost = estimate_tokens(text)
        if used + cost > budget:
            if not kept:  # the newest message alone is too long: keep its end
                row = dataclasses.replace(row, text=_keep_end(row.text or "", budget))
                kept.append(row)
                used += estimate_tokens(row_text(row) or "")
            break
        kept.append(row)
        used += cost
    return sorted(kept, key=lambda row: row.id), used


def _keep_end(text: str, limit: int) -> str:
    """The end of ``text`` that costs at most ``limit`` tokens, marked as cut."""
    while text and estimate_tokens(f"{CUT_MARK}{text}") > limit:
        text = text[max(len(text) // 10, 1) :]
    return f"{CUT_MARK}{text}" if text else ""
