"""One model attempt for one chat turn.

The worker, the terminal chat and the evals all get their replies here, so the evals
test the code that answers users. An answer that can't be sent raises ``ReplyFailure``;
the caller decides whether to try again or send a fixed text. Nothing here invents a
reply.
"""

import time
from collections.abc import Sequence
from dataclasses import dataclass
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
)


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
    history: Sequence[ChatMessage],
    *,
    now: datetime,
    turn_hint: str,
    memory: str = "",
) -> BotReply:
    """Ask the model once for the reply to ``history``, which ends with the user's turn.

    Args:
        now: The time the prompt shows the model.
        turn_hint: This turn's notes (``build_turn_hint`` plus any extras).
        memory: The "what you remember" block (``context.build_context``), if any.

    Raises:
        ReplyFailure: a safety filter blocked it, it was cut off, nothing was left
            after clean-up, or it is in a script the user never used.
        IntegrationError: the call itself failed.
    """
    started = time.perf_counter()
    result = await client.generate_chat(
        system=bundle.render(now=now, turn_hint=turn_hint, memory=memory),
        messages=list(history),
        options=bundle.settings.to_chat_options(),
    )
    latency_ms = round((time.perf_counter() - started) * 1000)

    text = clean_reply(result.text)
    problem = result.problem or (None if text else "empty")  # e.g. nothing but markdown
    if problem is None and is_unexpected_arabic(
        text, (m.content for m in history if m.role == "user")
    ):
        problem = "wrong_script"
    if problem:
        raise ReplyFailure(problem, result)
    return BotReply(
        text=text,
        turn_hint=turn_hint,
        latency_ms=latency_ms,
        prompt_version=bundle.version,
        result=result,
    )
