"""One call to the utility model that must answer with JSON of a known shape.

Folds, session summaries and fact extraction all use it. An answer that is blocked,
cut off, empty, or not the JSON that was asked for is a failed call, like a
provider error: the caller decides when to try again.
"""

import json
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.core.exceptions import IntegrationError
from app.integrations.base import AIGenerationResult, BaseAIClient, ChatMessage, ChatOptions

Answer = TypeVar("Answer", bound=BaseModel)


class UnusableAnswer(IntegrationError):
    """The utility model answered, but not with JSON that can be used."""

    def __init__(self, provider: str, reason: str) -> None:
        super().__init__(
            provider,
            f"The utility model's answer could not be used ({reason}).",
            error_code="UNUSABLE_ANSWER",
            details={"reason": reason},
        )
        self.reason = reason


async def ask_json(
    client: BaseAIClient,
    *,
    model: str,
    instructions: str,
    material: str,
    answer: type[Answer],
    max_tokens: int,
) -> Answer:
    """Ask for JSON that fits ``answer``; the model reads ``material`` as data.

    Raises:
        UnusableAnswer: blocked, cut off, empty, or not JSON of that shape.
        IntegrationError: the call itself failed.
    """
    result = await _ask(
        client, model, instructions, material, answer.model_json_schema(), max_tokens
    )
    try:
        return answer.model_validate_json(result.text)
    except ValidationError as exc:
        raise UnusableAnswer(result.provider, "not the JSON that was asked for") from exc


async def ask_json_value(
    client: BaseAIClient,
    *,
    model: str,
    instructions: str,
    material: str,
    schema: dict[str, Any],
    max_tokens: int,
) -> Any:
    """Ask for JSON described by ``schema`` and return it as parsed, unchecked.

    For answers whose parts are checked one by one, where one bad part must not
    cost the rest.

    Raises:
        UnusableAnswer: blocked, cut off, empty, or not JSON at all.
        IntegrationError: the call itself failed.
    """
    result = await _ask(client, model, instructions, material, schema, max_tokens)
    try:
        return json.loads(result.text)
    except json.JSONDecodeError as exc:
        raise UnusableAnswer(result.provider, "not JSON") from exc


async def _ask(
    client: BaseAIClient,
    model: str,
    instructions: str,
    material: str,
    schema: dict[str, Any],
    max_tokens: int,
) -> AIGenerationResult:
    result = await client.generate_chat(
        instructions,
        [ChatMessage(role="user", content=material)],
        # No thinking level is set: with "low", real summaries were quicker, but two of
        # four wrote a Gujarati name with Hindi vowel signs; none of seven did without.
        ChatOptions(model=model, max_tokens=max_tokens, temperature=0.0, json_schema=schema),
    )
    if result.problem:
        raise UnusableAnswer(result.provider, result.problem)
    return result
