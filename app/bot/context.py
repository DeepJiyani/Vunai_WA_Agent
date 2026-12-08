"""What the model sees for one turn: recent history and this turn's notes.

Phase 1 uses the last few messages as they are. Phase 2 replaces the fixed count with
a token budget, summaries and memory.
"""

from collections.abc import Collection, Sequence
from datetime import datetime, timedelta

from app.bot.turn_hint import build_turn_hint
from app.db.repos.messages import HistoryMessage
from app.integrations.base import ChatMessage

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
# Reactions and system notices are never part of the conversation.
SILENT_TYPES = frozenset({"reaction", "system", "request_welcome"})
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
