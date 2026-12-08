"""LLM-as-judge: scores a finished transcript on qualities rules can't measure.

The judge must be a different provider from the one being judged, so a model
never grades its own style.
"""

import json
from dataclasses import dataclass

from app.integrations.base import BaseAIClient, ChatMessage, ChatOptions

SCORE_KEYS = ("naturalness", "language", "register", "subtext", "context")

JUDGE_SYSTEM = """You evaluate a WhatsApp chatbot. You are a native-level speaker of Gujarati, \
Hindi and English, including romanized Gujarati/Hindi and code-mixed Hinglish/Gujlish.

Score the BOT's replies across the whole transcript, 1 (poor) to 5 (excellent):
- naturalness: sounds like a real friend texting, not an assistant or a translation.
- language: replies match the user's language AND script every turn; romanized input gets \
romanized replies; "ok"/emoji turns keep the conversation's language.
- register: everyday colloquial words; Hindi is not overly formal or shuddh; Gujarati sounds \
conversational; tu/tame/aap mirrored sensibly.
- subtext: responds to what the user feels or means, not just the literal words.
- context: remembers and correctly uses details from earlier turns (null if the chat is too \
short to tell).

Be strict: 5 means a native speaker would find nothing odd.
Respond with JSON only, no other text:
{"naturalness": n, "language": n, "register": n, "subtext": n, "context": n or null, \
"worst_turn": turn number or null, "notes": "one or two sentences on the main problem"}"""


@dataclass(frozen=True)
class JudgeVerdict:
    scores: dict[str, int | None]
    worst_turn: int | None
    notes: str
    error: str = ""


def format_transcript(exchanges: list[tuple[str, str]], title: str) -> str:
    lines = [f"Scenario: {title}", ""]
    for number, (user, bot) in enumerate(exchanges, start=1):
        lines.append(f"Turn {number}")
        lines.append(f"USER: {user}")
        lines.append(f"BOT: {bot}")
        lines.append("")
    return "\n".join(lines)


async def judge_transcript(
    client: BaseAIClient,
    options: ChatOptions,
    title: str,
    exchanges: list[tuple[str, str]],
) -> JudgeVerdict:
    """Ask the judge model to score ``exchanges`` (pairs of user text and bot reply).

    Provider errors propagate so the caller can retry them.
    """
    result = await client.generate_chat(
        system=JUDGE_SYSTEM,
        messages=[ChatMessage(role="user", content=format_transcript(exchanges, title))],
        options=options,
    )
    return parse_verdict(result.text)


def parse_verdict(text: str) -> JudgeVerdict:
    """Extract the JSON object from the judge's reply."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return JudgeVerdict(scores={}, worst_turn=None, notes="", error="no JSON in judge reply")
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        return JudgeVerdict(scores={}, worst_turn=None, notes="", error=f"bad JSON: {exc}")

    scores = {key: _as_score(data.get(key)) for key in SCORE_KEYS}
    worst = data.get("worst_turn")
    return JudgeVerdict(
        scores=scores,
        worst_turn=worst if isinstance(worst, int) else None,
        notes=str(data.get("notes", "")),
    )


def _as_score(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return max(1, min(5, round(value)))
