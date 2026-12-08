"""Chat turns try the model at most three times, and only for failures worth retrying."""

from datetime import datetime

import pytest

from app.bot.prompt_loader import IST, load_prompt
from app.bot.reply import BotReply, ReplyFailure, generate_reply
from app.core.exceptions import (
    AuthenticationError,
    GeminiIntegrationError,
    RateLimitExceededError,
)
from app.integrations.base import AIGenerationResult, ChatMessage
from app.integrations.fake_client import FakeAnswer, FakeClient
from app.worker import model_call

EMPTY = AIGenerationResult(text="", provider="gemini", model="m")


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(model_call, "RETRY_BASE_DELAY_S", 0.0)


async def answer_with(*answers: FakeAnswer) -> tuple[FakeClient, BotReply | Exception]:
    client = FakeClient(answers)
    bundle = load_prompt("gemini", "m")
    history = [ChatMessage(role="user", content="kem cho")]

    async def attempt() -> BotReply:
        now = datetime(2026, 12, 11, 9, 0, tzinfo=IST)
        return await generate_reply(client, bundle, history, now=now, turn_hint="")

    try:
        return client, await model_call.reply_with_retries(attempt)
    except Exception as exc:
        return client, exc


async def test_a_good_answer_needs_one_call() -> None:
    client, reply = await answer_with("Majama")
    assert isinstance(reply, BotReply) and len(client.calls) == 1


async def test_unusable_answers_and_server_errors_are_retried() -> None:
    busy = GeminiIntegrationError("busy", status_code=503)
    client, reply = await answer_with(EMPTY, busy, "Majama")
    assert isinstance(reply, BotReply) and reply.text == "Majama"
    assert len(client.calls) == 3


async def test_at_most_three_calls() -> None:
    client, outcome = await answer_with(EMPTY, EMPTY, EMPTY, "never asked")
    assert isinstance(outcome, ReplyFailure) and outcome.kind == "empty"
    assert len(client.calls) == 3


async def test_authentication_errors_are_not_retried() -> None:
    client, outcome = await answer_with(AuthenticationError(), "never asked")
    assert isinstance(outcome, AuthenticationError)
    assert len(client.calls) == 1


async def test_a_later_turn_asks_the_model_only_once() -> None:
    client = FakeClient([GeminiIntegrationError("busy", status_code=503), "never asked"])
    bundle = load_prompt("gemini", "m")
    history = [ChatMessage(role="user", content="kem cho")]
    now = datetime(2026, 12, 11, 9, 0, tzinfo=IST)

    with pytest.raises(GeminiIntegrationError):
        await model_call.reply_with_retries(
            lambda: generate_reply(client, bundle, history, now=now, turn_hint=""), attempts=1
        )
    assert len(client.calls) == 1


@pytest.mark.parametrize(
    "error",
    [
        GeminiIntegrationError("high demand", status_code=503),
        GeminiIntegrationError("network", status_code=504),
        GeminiIntegrationError("unexpected", status_code=500),
        RateLimitExceededError("gemini", "per minute limit"),
    ],
)
def test_busy_and_unreachable_providers_are_an_overload(error: Exception) -> None:
    assert model_call.is_overload(error)


@pytest.mark.parametrize(
    "error",
    [
        ReplyFailure("empty", EMPTY),
        ReplyFailure("blocked", EMPTY),
        ReplyFailure("cut_off", EMPTY),
        ReplyFailure("wrong_script", EMPTY),
        AuthenticationError(),
        GeminiIntegrationError("bad request", status_code=400),
        RuntimeError("bug"),
    ],
)
def test_answers_that_waiting_cannot_fix_are_not_an_overload(error: Exception) -> None:
    assert not model_call.is_overload(error)
