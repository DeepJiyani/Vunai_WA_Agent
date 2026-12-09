"""The fold: what the utility model is asked, and which answers are refused."""

import json
from datetime import UTC, date, datetime

import pytest

from app.bot.tokens import estimate_tokens
from app.core.exceptions import GeminiIntegrationError
from app.db.repos.messages import HistoryMessage, Role
from app.integrations.base import AIGenerationResult, ChatMessage
from app.integrations.fake_client import FakeClient
from app.memory import summarizer
from app.memory.json_call import UnusableAnswer
from app.worker.session_work import FOLD_INPUT_TOKENS, RAW_AFTER_FOLD_TOKENS, rows_to_fold

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
TURNS = [
    ChatMessage("user", "Diu javu chhe december ma"),
    ChatMessage("assistant", "Saras. Ketla divas?"),
    ChatMessage("user", "tran divas, મિહિર pan aavse"),
]


def answer(summary: str) -> str:
    return json.dumps({"summary": summary}, ensure_ascii=False)


async def fold(client: FakeClient, rolling_summary: str | None = None) -> str:
    return await summarizer.fold(
        client, model="utility-model", rolling_summary=rolling_summary, turns=TURNS
    )


async def test_the_fold_request_has_the_notes_so_far_and_the_next_turns() -> None:
    client = FakeClient([answer("The user plans three days in Diu with મિહિર.")])

    notes = await fold(client, "The user wants a holiday in December.")

    assert notes == "The user plans three days in Diu with મિહિર."
    call = client.calls[0]
    assert call.system == summarizer.FOLD_PROMPT and "180 words" in summarizer.FOLD_PROMPT
    assert [m.role for m in call.messages] == ["user"]
    assert call.messages[0].content == (
        "NOTES SO FAR\nThe user wants a holiday in December.\n\n"
        "NEXT PART OF THE CONVERSATION\n"
        "User: Diu javu chhe december ma\n"
        "Assistant: Saras. Ketla divas?\n"
        "User: tran divas, મિહિર pan aavse"
    )
    assert call.options.model == "utility-model"
    assert call.options.json_schema is not None
    assert call.options.json_schema["required"] == ["summary"]
    assert call.options.temperature == 0.0


async def test_the_first_fold_says_that_there_are_no_notes_yet() -> None:
    client = FakeClient()  # answers with the smallest JSON the schema allows
    assert await fold(client) == "Fake text"
    assert client.calls[0].messages[0].content.startswith("NOTES SO FAR\n(none yet)\n\n")


async def test_long_numbers_never_reach_the_notes_or_the_summary() -> None:
    said = "The user got OTP 482913 and typed card 4111 1111 1111 1111 on 8 December."
    client = FakeClient([answer(said), answer(said)])
    expected = "The user got OTP [number removed] and typed card [number removed] on 8 December."

    assert await fold(client) == expected
    assert await summarise(client) == expected


async def test_line_breaks_in_the_notes_become_one_paragraph() -> None:
    client = FakeClient([answer("  First line.\n\nSecond   line. ")])
    assert await fold(client) == "First line. Second line."


@pytest.mark.parametrize(
    "bad",
    [
        "not json at all",
        '{"notes": "wrong key"}',
        '{"summary": 5}',
        answer("   "),
        AIGenerationResult(text="", provider="gemini", model="m", refusal="safety"),
        AIGenerationResult(text='{"summary": "cut', provider="gemini", model="m", cut_off=True),
    ],
)
async def test_an_answer_that_is_not_usable_notes_is_a_failed_call(
    bad: str | AIGenerationResult,
) -> None:
    with pytest.raises(UnusableAnswer):
        await fold(FakeClient([bad]))


async def test_a_provider_error_is_passed_on() -> None:
    with pytest.raises(GeminiIntegrationError):
        await fold(FakeClient([GeminiIntegrationError("busy", status_code=503)]))


# --- the summary of a session that is over (U13) ----------------------------------------


async def summarise(client: FakeClient, rolling_summary: str | None = None) -> str:
    return await summarizer.summarise(
        client,
        model="utility-model",
        rolling_summary=rolling_summary,
        turns=TURNS,
        session_date=date(2026, 12, 7),
    )


async def test_the_summary_request_of_a_short_session_has_the_whole_conversation() -> None:
    client = FakeClient([answer("The user plans three days in Diu from 20 December 2026.")])

    summary = await summarise(client)

    assert summary == "The user plans three days in Diu from 20 December 2026."
    call = client.calls[0]
    assert call.system == summarizer.SUMMARY_PROMPT and "120 words" in summarizer.SUMMARY_PROMPT
    assert call.messages[0].content == (
        "DATE OF THE CONVERSATION\nMonday, 7 December 2026\n\n"
        "NOTES ON ITS EARLIER PART\n(none: the whole conversation follows)\n\n"
        "THE CONVERSATION\n"
        "User: Diu javu chhe december ma\n"
        "Assistant: Saras. Ketla divas?\n"
        "User: tran divas, મિહિર pan aavse"
    )
    assert call.options.model == "utility-model"
    assert call.options.json_schema is not None and call.options.temperature == 0.0


async def test_the_summary_request_of_a_folded_session_has_the_notes_and_only_the_rest() -> None:
    client = FakeClient()

    assert await summarise(client, "The user wants a holiday in December.") == "Fake text"
    assert client.calls[0].messages[0].content == (
        "DATE OF THE CONVERSATION\nMonday, 7 December 2026\n\n"
        "NOTES ON ITS EARLIER PART\nThe user wants a holiday in December.\n\n"
        "THE REST OF THE CONVERSATION\n"
        "User: Diu javu chhe december ma\n"
        "Assistant: Saras. Ketla divas?\n"
        "User: tran divas, મિહિર pan aavse"
    )


async def test_a_summary_that_is_empty_or_not_json_is_a_failed_call() -> None:
    for bad in ("no json", answer("  ")):
        with pytest.raises(UnusableAnswer):
            await summarise(FakeClient([bad]))


# --- which messages a fold takes -------------------------------------------------------


def row(id: int, role: Role, text: str | None, type: str = "text") -> HistoryMessage:
    return HistoryMessage(
        id=id, role=role, type=type, text=text, reply_to_wa_id=None, sent_at=NOW, created_at=NOW
    )


def chat(messages: int) -> list[HistoryMessage]:
    text = "આજે ઓફિસમાં આખો દિવસ મીટિંગ જ ચાલી, માથું દુખે છે"
    return [row(n, "user" if n % 2 else "assistant", f"{n} {text}") for n in range(1, messages + 1)]


def cost(rows: list[HistoryMessage]) -> int:
    return sum(estimate_tokens(r.text or "") for r in rows)


def test_a_fold_takes_the_oldest_messages_and_leaves_the_newest_raw() -> None:
    rows = chat(100)
    taken = rows_to_fold(rows)
    left = rows[len(taken) :]

    assert taken == rows[: len(taken)] and taken  # the oldest, with no holes
    assert cost(left) <= RAW_AFTER_FOLD_TOKENS < cost(left) + 2 * cost(rows[:1])
    assert cost(taken) <= FOLD_INPUT_TOKENS
    assert taken[-1].role == "assistant" and left[0].role == "user"


def test_a_very_long_backlog_is_folded_a_part_at_a_time() -> None:
    rows = chat(400)
    taken = rows_to_fold(rows)
    assert FOLD_INPUT_TOKENS - cost(rows[:1]) < cost(taken) <= FOLD_INPUT_TOKENS + cost(rows[:1])
    assert taken[0].id == 1 and taken[-1].role == "assistant"


def test_a_short_session_has_nothing_to_fold() -> None:
    assert rows_to_fold(chat(10)) == []
    assert rows_to_fold([]) == []
