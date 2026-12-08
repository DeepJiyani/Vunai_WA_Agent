"""Summaries of a conversation, written by the utility model.

``fold`` keeps the running notes of a long session: its older turns leave the raw
history and stay in the prompt as these notes. The summary of a closed session
follows in the same module.
"""

from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, Field

from app.integrations.base import BaseAIClient, ChatMessage
from app.memory.json_call import UnusableAnswer, ask_json

PROMPTS_DIR = Path(__file__).parent / "prompts"
FOLD_PROMPT = (PROMPTS_DIR / "fold.md").read_text(encoding="utf-8").strip()
FOLD_MAX_OUTPUT_TOKENS = 600  # 180 English words are about 250 tokens
NO_NOTES = "(none yet)"
SPEAKERS = {"user": "User", "assistant": "Assistant"}


class Summary(BaseModel):
    summary: str = Field(description="The notes, in plain English, as one paragraph")


def transcript(turns: Sequence[ChatMessage]) -> str:
    """A conversation as the utility model reads it: one speaker a line."""
    return "\n".join(f"{SPEAKERS[turn.role]}: {turn.content}" for turn in turns)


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
    answer = await ask_json(
        client,
        model=model,
        instructions=FOLD_PROMPT,
        material=material,
        answer=Summary,
        max_tokens=FOLD_MAX_OUTPUT_TOKENS,
    )
    notes = " ".join(answer.summary.split())
    if not notes:
        raise UnusableAnswer("utility", "empty notes")
    return notes
