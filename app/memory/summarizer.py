"""Summaries of a conversation, written by the utility model.

``fold`` keeps the running notes of a long session: its older turns leave the raw
history and stay in the prompt as these notes. ``summarise`` writes what is kept of
a session once it is over; the next conversation starts with it.
"""

from collections.abc import Sequence
from datetime import date
from pathlib import Path

from pydantic import BaseModel, Field

from app.integrations.base import BaseAIClient, ChatMessage
from app.memory.json_call import UnusableAnswer, ask_json
from app.memory.numbers import remove_long_numbers

PROMPTS_DIR = Path(__file__).parent / "prompts"
FOLD_PROMPT = (PROMPTS_DIR / "fold.md").read_text(encoding="utf-8").strip()
SUMMARY_PROMPT = (PROMPTS_DIR / "session_summary.md").read_text(encoding="utf-8").strip()
FOLD_MAX_OUTPUT_TOKENS = 600  # 180 English words are about 250 tokens
SUMMARY_MAX_OUTPUT_TOKENS = 500  # 120 words
NO_NOTES = "(none yet)"
NO_EARLIER_PART = "(none: the whole conversation follows)"
SPEAKERS = {"user": "User", "assistant": "Assistant"}


class Summary(BaseModel):
    summary: str = Field(description="The notes, in plain English, as one paragraph")


def transcript(turns: Sequence[ChatMessage]) -> str:
    """A conversation as the utility model reads it: one speaker a line."""
    return "\n".join(f"{SPEAKERS[turn.role]}: {turn.content}" for turn in turns)


def written_date(day: date) -> str:
    """A date as the notes spell it: "Monday, 14 December 2026"."""
    return f"{day:%A}, {day.day} {day:%B %Y}"


async def fold(
    client: BaseAIClient,
    *,
    model: str,
    rolling_summary: str | None,
    turns: Sequence[ChatMessage],
) -> str:
    """The session's new running notes: the notes so far plus ``turns``, its next part.

    Raises:
        UnusableAnswer: the answer was not usable JSON, or the notes were empty.
        IntegrationError: the call itself failed.
    """
    material = (
        f"NOTES SO FAR\n{(rolling_summary or '').strip() or NO_NOTES}\n\n"
        f"NEXT PART OF THE CONVERSATION\n{transcript(turns)}"
    )
    return await _notes(client, model, FOLD_PROMPT, material, FOLD_MAX_OUTPUT_TOKENS)


async def summarise(
    client: BaseAIClient,
    *,
    model: str,
    rolling_summary: str | None,
    turns: Sequence[ChatMessage],
    session_date: date,
) -> str:
    """The summary of a session that is over.

    ``turns`` are the turns that were never folded; what came before them is in
    ``rolling_summary``. ``session_date`` is the day it started, where the user lives.

    Raises:
        UnusableAnswer: the answer was not usable JSON, or the summary was empty.
        IntegrationError: the call itself failed.
    """
    earlier = (rolling_summary or "").strip()
    heading = "THE REST OF THE CONVERSATION" if earlier else "THE CONVERSATION"
    material = (
        f"DATE OF THE CONVERSATION\n{written_date(session_date)}\n\n"
        f"NOTES ON ITS EARLIER PART\n{earlier or NO_EARLIER_PART}\n\n"
        f"{heading}\n{transcript(turns)}"
    )
    return await _notes(client, model, SUMMARY_PROMPT, material, SUMMARY_MAX_OUTPUT_TOKENS)


async def _notes(
    client: BaseAIClient, model: str, instructions: str, material: str, max_tokens: int
) -> str:
    answer = await ask_json(
        client,
        model=model,
        instructions=instructions,
        material=material,
        answer=Summary,
        max_tokens=max_tokens,
    )
    # The prompts say so too, but code makes sure: no OTP or card number is kept.
    notes = remove_long_numbers(" ".join(answer.summary.split()))
    if not notes:
        raise UnusableAnswer("utility", "empty notes")
    return notes
