"""One model attempt for one chat turn.

The worker, the terminal chat and the evals all get their replies here, so the evals
test the code that answers users. An answer that can't be sent raises ``ReplyFailure``;
the caller decides whether to try again or send a fixed text. Nothing here invents a
reply.
"""

import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from app.bot.cleanup import clean_reply
from app.bot.language import is_unexpected_arabic
from app.bot.prompt_loader import PromptBundle
from app.core.exceptions import IntegrationError
from app.integrations.base import (
    AIGenerationResult,
    AnswerProblem,
    BaseAIClient,
    ChatMessage,
    ToolChoice,
    ToolSpec,
    Turn,
)

# The model's own notes about the turn, written as the reply ("The user wants me to
# ..."), seen with tools declared on 9 December 2026. A reply never speaks of "the user".
_REASONING = re.compile(
    r"\bthe user(?:'s)? (?:wants|wanted|asks|asked|asking|is asking|trying|says|said|"
    r"wrote|has|seems|is|might|would|requests|requested|needs)\b|\bno tool is needed\b"
    # The prompt's own style rules repeated as notes (11 December 2026: "Gujlish (romanized
    # Gujarati). Plain text, no markdown, WhatsApp style." went out as a reply).
    r"|\bno markdown\b|\bwhatsapp style\b|\bromanized (?:gujarati|hindi)\b",
    re.IGNORECASE,
)


def _names_a_tool(text: str, tools: Sequence[ToolSpec]) -> bool:
    """Whether the reply names one of the declared tools ("current_time tool to get the
    time"): the model's notes, never something said to the user. Only names with an
    underscore: "remember" and "forget" are ordinary words."""
    return any(
        re.search(rf"\b{re.escape(tool.name)}\b", text) for tool in tools if "_" in tool.name
    )


def _writes_a_call(text: str, tools: Sequence[ToolSpec]) -> bool:
    """Whether the reply is a tool call written out as text ("call:set_reminder(when=
    ...)" or "set_reminder(remind_at=...)"), seen in the time-phrase evals on 10
    December 2026. Such a text would reach the user as it is."""
    names = "|".join(re.escape(tool.name) for tool in tools)
    return re.search(rf"\b(?:{names})\s*\(", text) is not None


class ReplyFailure(IntegrationError):
    """The model answered, but not with a reply that can be sent.

    It is a 502 like other provider failures, so the usual retry rules try again.
    ``result`` keeps the answer's finish reason and token counts for the usage log.
    """

    def __init__(self, kind: AnswerProblem, result: AIGenerationResult) -> None:
        super().__init__(
            result.provider,
            f"The model's reply could not be used ({kind}).",
            error_code="UNUSABLE_REPLY",
            details={"kind": kind, "finish_reason": result.finish_reason},
        )
        self.kind: AnswerProblem = kind
        self.result = result


@dataclass(frozen=True)
class BotReply:
    """One bot turn plus the diagnostics needed to evaluate it."""

    text: str
    turn_hint: str
    latency_ms: int
    prompt_version: str
    result: AIGenerationResult


async def generate_reply(
    client: BaseAIClient,
    bundle: PromptBundle,
    history: Sequence[Turn],
    *,
    now: datetime,
    turn_hint: str,
    memory: str = "",
    tools: tuple[ToolSpec, ...] | None = None,
    tool_choice: ToolChoice = "auto",
) -> BotReply:
    """Ask the model once for the reply to ``history``, which ends with the user's turn,
    or within a tool run with the results of the model's last calls.

    Args:
        now: The time the prompt shows the model.
        turn_hint: This turn's notes (``build_turn_hint`` plus any extras).
        memory: The "what you remember" block (``context.build_context``), if any.
        tools: The tools the model may ask for. An answer that asks for them comes back
            with empty text and its calls in ``result``.
        tool_choice: "none" makes the model answer in text although tools are declared.

    Raises:
        ReplyFailure: a safety filter blocked it, it was cut off, nothing was left
            after clean-up, or it is in a script the user never used.
        IntegrationError: the call itself failed.
    """
    options = bundle.settings.to_chat_options()
    if tools:
        options = replace(options, tools=tools, tool_choice=tool_choice)
    started = time.perf_counter()
    result = await client.generate_chat(
        system=bundle.render(now=now, turn_hint=turn_hint, memory=memory),
        messages=list(history),
        options=options,
    )
    latency_ms = round((time.perf_counter() - started) * 1000)
    if result.problem:
        raise ReplyFailure(result.problem, result)
    if result.tool_calls:  # its text, if any, is never sent (one reply per turn)
        return BotReply(
            text="",
            turn_hint=turn_hint,
            latency_ms=latency_ms,
            prompt_version=bundle.version,
            result=result,
        )

    text = clean_reply(result.text)
    problem: AnswerProblem | None = None if text else "empty"  # e.g. nothing but markdown
    users_texts = (t.content for t in history if isinstance(t, ChatMessage) and t.role == "user")
    if problem is None and is_unexpected_arabic(text, users_texts):
        problem = "wrong_script"
    if problem is None and _REASONING.search(text):
        problem = "reasoning"
    if problem is None and tools and _writes_a_call(text, tools):
        problem = "tool_text"
    if problem is None and tools and _names_a_tool(text, tools):
        problem = "reasoning"
    if problem:
        raise ReplyFailure(problem, result)
    return BotReply(
        text=text,
        turn_hint=turn_hint,
        latency_ms=latency_ms,
        prompt_version=bundle.version,
        result=result,
    )
