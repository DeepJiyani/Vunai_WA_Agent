"""generate_reply with the fake model, ChatSession on top of it, and the fake model (U4)."""

from datetime import datetime
from typing import Any

import pytest
from pydantic import ValidationError

from app.bot.chat_session import ChatSession
from app.bot.prompt_loader import IST, load_prompt
from app.bot.refusal import DECLINED_PLACEHOLDER
from app.bot.reply import BotReply, ReplyFailure, generate_reply
from app.core.config import Settings
from app.core.exceptions import ProviderNotFoundError
from app.integrations.base import USAGE_KEYS, AIGenerationResult, ChatMessage, ToolSpec
from app.integrations.fake_client import FakeClient, fake_tool_turn
from app.services.ai_service import AIService

NOW = datetime(2026, 12, 11, 9, 30, tzinfo=IST)
HISTORY = [ChatMessage(role="user", content="kem cho")]


def gemini_result(text: str = "", **fields: Any) -> AIGenerationResult:
    return AIGenerationResult(text=text, provider="gemini", model="m", **fields)


async def reply_from(client: FakeClient) -> BotReply:
    return await generate_reply(
        client, load_prompt("gemini", "m"), HISTORY, now=NOW, turn_hint="HINT"
    )


async def test_a_normal_reply_is_cleaned_and_described() -> None:
    client = FakeClient(["**Majama** che.\n- tame?"])
    reply = await reply_from(client)

    assert reply.text == "Majama che.\ntame?"
    assert reply.turn_hint == "HINT"
    assert reply.prompt_version == load_prompt("gemini", "m").version
    assert reply.result.finish_reason == "STOP"
    call = client.calls[0]
    assert call.system and "HINT" in call.system and "9:30 AM IST" in call.system
    assert call.messages == HISTORY
    assert call.options.model == "m"
    assert call.options.tools is None


@pytest.mark.parametrize(
    "leaked",
    [
        "The user wants me to forget something about a daughter, but I have none.",
        "The user's asking for the time.\nIt is 9:30.",
        "Language: Hinglish. No tool is needed. Maine save kar liya",
        "Gujlish (romanized Gujarati).\nPlain text, no markdown, WhatsApp style.\nAtyare 4 vagya",
    ],
)
async def test_the_models_notes_instead_of_a_reply_are_unusable(leaked: str) -> None:
    with pytest.raises(ReplyFailure) as failure:
        await reply_from(FakeClient([leaked]))
    assert failure.value.kind == "reasoning"


@pytest.mark.parametrize(
    "written",
    [
        'call:set_reminder(when="2026-12-12 12:00", text="છોડને પાણી આપવાનું")',
        'set_reminder(remind_at="2026-12-10 21:30", message="oven check karna")',
    ],
)
async def test_a_tool_call_written_as_text_is_unusable(written: str) -> None:
    """Seen in the time-phrase evals on 10 December 2026: it would reach the user."""
    spec = ToolSpec("set_reminder", "Set one.", {"type": "object", "properties": {}})
    with pytest.raises(ReplyFailure) as failure:
        await generate_reply(
            FakeClient([written]),
            load_prompt("gemini", "m"),
            HISTORY,
            now=NOW,
            turn_hint="HINT",
            tools=(spec,),
        )
    assert failure.value.kind == "tool_text"


async def test_a_reply_naming_a_tool_is_the_models_notes() -> None:
    """Seen in the agent evals on 11 December 2026: "current_time tool to get the time"."""
    spec = ToolSpec("current_time", "The time.", {"type": "object", "properties": {}})
    with pytest.raises(ReplyFailure) as failure:
        await generate_reply(
            FakeClient(["current_time tool to get the current time. Atyare 4:02 vagya che."]),
            load_prompt("gemini", "m"),
            HISTORY,
            now=NOW,
            turn_hint="HINT",
            tools=(spec,),
        )
    assert failure.value.kind == "reasoning"


async def test_a_tool_name_in_plain_words_is_fine() -> None:
    spec = ToolSpec("set_reminder", "Set one.", {"type": "object", "properties": {}})
    reply = await generate_reply(
        FakeClient(["Done, reminder set for 9:30 PM (today)."]),
        load_prompt("gemini", "m"),
        HISTORY,
        now=NOW,
        turn_hint="HINT",
        tools=(spec,),
    )
    assert reply.text.startswith("Done")


async def test_a_reply_about_some_user_manual_is_fine() -> None:
    reply = await reply_from(FakeClient(["Check the user manual of the phone first."]))
    assert reply.text.startswith("Check the user manual")


async def test_an_answer_with_tool_calls_has_no_text_to_send() -> None:
    spec = ToolSpec("current_time", "The time.", {"type": "object", "properties": {}})
    client = FakeClient([fake_tool_turn(("current_time", {}), text="**Checking**")])
    reply = await generate_reply(
        client, load_prompt("gemini", "m"), HISTORY, now=NOW, turn_hint="", tools=(spec,)
    )
    assert reply.text == ""
    assert [c.name for c in reply.result.tool_calls] == ["current_time"]
    assert client.calls[0].options.tools == (spec,)
    assert client.calls[0].options.tool_choice == "auto"
    assert client.calls[0].options.model == "m"  # the prompt's own settings are kept


async def test_tool_choice_none_is_passed_on() -> None:
    spec = ToolSpec("current_time", "The time.", {"type": "object", "properties": {}})
    client = FakeClient(["It is 9:30."])
    reply = await generate_reply(
        client,
        load_prompt("gemini", "m"),
        HISTORY,
        now=NOW,
        turn_hint="",
        tools=(spec,),
        tool_choice="none",
    )
    assert reply.text == "It is 9:30."
    assert client.calls[0].options.tool_choice == "none"


async def test_a_reply_in_urdu_script_to_a_hindi_message_is_refused() -> None:
    history = [ChatMessage(role="user", content="आज बहुत थक गया यार")]
    client = FakeClient(["آج آرام کر لو، کل دیکھیں گے۔"])
    with pytest.raises(ReplyFailure) as failure:
        await generate_reply(client, load_prompt("gemini", "m"), history, now=NOW, turn_hint="H")
    assert failure.value.kind == "wrong_script"
    assert failure.value.status_code == 502  # retried like any unusable reply


async def test_a_reply_in_urdu_script_is_sent_to_a_user_who_writes_urdu() -> None:
    history = [ChatMessage(role="user", content="آج بہت تھک گیا ہوں")]
    client = FakeClient(["آج آرام کر لو، کل دیکھیں گے۔"])
    reply = await generate_reply(
        client, load_prompt("gemini", "m"), history, now=NOW, turn_hint="H"
    )
    assert reply.text.startswith("آج")


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        (gemini_result(text="   "), "empty"),
        (gemini_result(text="```\n```"), "empty"),
        (gemini_result(refusal="safety"), "blocked"),
        (gemini_result(text="Half a sent", finish_reason="MAX_TOKENS", cut_off=True), "cut_off"),
    ],
)
async def test_unusable_answers_raise_reply_failure(answer: AIGenerationResult, kind: str) -> None:
    with pytest.raises(ReplyFailure) as failure:
        await reply_from(FakeClient([answer]))
    assert failure.value.kind == kind
    assert failure.value.result is answer  # kept for the usage log
    assert failure.value.status_code == 502  # retried like other provider failures


async def test_provider_errors_pass_through() -> None:
    with pytest.raises(TimeoutError):
        await reply_from(FakeClient([TimeoutError("slow")]))


async def test_chat_session_recovers_from_a_gemini_block() -> None:
    decline = "Aa vishe madad nahi kari shakay."
    client = FakeClient([gemini_result(refusal="prohibited_content"), decline])
    session = ChatSession(client=client, bundle=load_prompt("gemini", "m"), clock=lambda: NOW)

    reply = await session.send("blocked text")

    assert reply.text == decline
    assert client.calls[1].messages[-1].content == DECLINED_PLACEHOLDER
    assert [m.content for m in session.history] == [DECLINED_PLACEHOLDER, reply.text]


async def test_chat_session_keeps_history_unchanged_after_a_failure() -> None:
    session = ChatSession(client=FakeClient([gemini_result()]), bundle=load_prompt("gemini", "m"))
    with pytest.raises(ReplyFailure):
        await session.send("hello")
    assert session.history == []
    assert (await session.send("hello")).text.startswith("Fake reply 2")


async def test_fake_default_reply_quotes_the_last_message() -> None:
    client = FakeClient()
    long_text = "x" * 100
    result = await client.generate_chat(None, [ChatMessage(role="user", content=long_text)])
    assert result.text == f"Fake reply 1 to: {'x' * 40}…"
    assert result.usage is not None and set(result.usage) == set(USAGE_KEYS)
    assert result.usage["input_tokens"] == 25


async def test_fake_waits_for_its_delay() -> None:
    client = FakeClient(delay=0.01)
    result = await client.generate_text("hi")
    assert result.text == "Fake reply 1 to: hi"


async def test_fake_default_reply_lists_the_notes_its_prompt_carried() -> None:
    client = FakeClient()
    system = (
        "RULES\n- be kind\n\nWHAT YOU REMEMBER\nThese are your notes.\n\nAbout them:\n"
        "- Name is મીરા\n\nMay matter now:\n- Lives in Rajkot\n\nTHIS TURN\n- a note on the turn"
    )
    result = await client.generate_chat(system, [ChatMessage(role="user", content="hi")])
    assert result.text == "Fake reply 1 to: hi (remembers: Name is મીરા; Lives in Rajkot)"


def test_fake_provider_is_refused_in_production() -> None:
    with pytest.raises(ValidationError, match="not production"):
        Settings(_env_file=None, ENVIRONMENT="production", LLM_PROVIDER="fake")  # type: ignore[call-arg]


def test_fake_client_is_served_only_when_configured() -> None:
    fake = Settings(_env_file=None, LLM_PROVIDER="fake")  # type: ignore[call-arg]
    assert isinstance(AIService(fake).get_provider_client("fake"), FakeClient)
    real = Settings(_env_file=None)  # type: ignore[call-arg]
    with pytest.raises(ProviderNotFoundError):
        AIService(real).get_provider_client("fake")
