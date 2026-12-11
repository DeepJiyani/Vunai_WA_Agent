"""U5: the agent loop with the fake model and the journal in memory."""

import asyncio
from collections.abc import Sequence
from datetime import datetime
from typing import Any, cast
from zoneinfo import ZoneInfo

import asyncpg
import pytest
from pydantic import BaseModel, Field

from app.agent.digest import with_report
from app.agent.journal import MemoryJournal
from app.agent.loop import STEPS_USED_NOTE, TIME_USED_NOTE, AgentLoop, Limits, RunResult
from app.agent.registry import (
    NoArgs,
    Registry,
    Report,
    Tool,
    ToolContext,
    ToolOutput,
    ToolRefused,
    ToolScope,
)
from app.bot.prompt_loader import load_prompt
from app.bot.reply import BotReply, generate_reply
from app.db.pool import Connection
from app.db.repos.conversations import Claim, LockLost
from app.integrations.base import ChatMessage, ModelTurn, ToolResults, Turn
from app.integrations.fake_client import FakeAnswer, FakeClient, fake_tool_turn
from app.messaging.fallbacks import fallback_text

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 14, 9, 0, tzinfo=IST)
BUNDLE = load_prompt("gemini", "m")
HISTORY = [ChatMessage(role="user", content="Remember that I live in Surat")]


class TextArgs(BaseModel):
    text: str = Field(max_length=40)


class Echo(Tool[TextArgs]):
    name = "echo"
    description = "Says the text back."
    args = TextArgs
    risk = "READ"

    async def run(self, ctx: ToolContext, args: TextArgs) -> ToolOutput:
        return ToolOutput(payload={"said": args.text}, checkable=(args.text,))


class Save(Tool[TextArgs]):
    name = "save"
    description = "Saves the text."
    args = TextArgs
    risk = "WRITE"
    transactional = True

    def __init__(self) -> None:
        self.saved: list[str] = []
        self.keys: list[Any] = []
        self.lose_lock_on: str | None = None  # this text loses the lock, once

    def redact(self, args: TextArgs) -> dict[str, Any]:
        return {"chars": len(args.text)}

    async def apply(self, conn: Connection, ctx: ToolContext, args: TextArgs) -> ToolOutput:
        if args.text == self.lose_lock_on:
            self.lose_lock_on = None
            raise LockLost(Claim(user_id=1, token=1, lease_seconds=60))
        if args.text.startswith("1234"):
            raise ToolRefused("long_number", "Notes may not hold long numbers.")
        self.saved.append(args.text)
        self.keys.append(ctx.key)
        return ToolOutput(
            payload={"saved": args.text},
            digest_line=f"Saved: {args.text}",
            report=Report("saved", args.text),
        )


class Slow(Tool[NoArgs]):
    name = "slow"
    description = "Takes its time."
    args = NoArgs
    risk = "READ"
    timeout_s = 0.05

    async def run(self, ctx: ToolContext, args: NoArgs) -> ToolOutput:
        await asyncio.sleep(1)
        return ToolOutput(payload={})


class Broken(Tool[NoArgs]):
    name = "broken"
    description = "Always fails."
    args = NoArgs
    risk = "READ"

    async def run(self, ctx: ToolContext, args: NoArgs) -> ToolOutput:
        raise RuntimeError("the user's words could be in here")


class Pay(Tool[NoArgs]):
    name = "pay"
    description = "Pays."
    args = NoArgs
    risk = "IRREVERSIBLE"

    def __init__(self) -> None:
        self.runs = 0

    async def run(self, ctx: ToolContext, args: NoArgs) -> ToolOutput:
        self.runs += 1
        return ToolOutput(payload={})


class Rig:
    """A loop on the fake model, with a clock the test moves."""

    def __init__(self, *answers: FakeAnswer, seconds_per_call: float = 0.0) -> None:
        self.client = FakeClient(answers)
        self.save, self.pay = Save(), Pay()
        self.registry = Registry([Echo(), self.save, Slow(), Broken(), self.pay])
        self.journal = MemoryJournal()
        self.clock = 0.0
        self.seconds_per_call = seconds_per_call
        self.known_text = ""

    async def step(self, turns: Sequence[Turn], note: str | None) -> BotReply:
        self.clock += self.seconds_per_call
        return await generate_reply(
            self.client,
            BUNDLE,
            [*HISTORY, *turns],
            now=NOW,
            turn_hint=note or "",
            tools=self.registry.specs(),
            tool_choice="none" if note else "auto",
        )

    async def run(self, limits: Limits | None = None) -> RunResult:
        scope = ToolScope(
            pool=cast(asyncpg.Pool, None),
            user_id=1,
            session_id=None,
            now=NOW,
            timezone="Asia/Kolkata",
        )
        loop = AgentLoop(
            model=self.step,
            registry=self.registry,
            journal=self.journal,
            scope=scope,
            language="en",
            limits=limits,
            clock=lambda: self.clock,
            known_text=self.known_text,
        )
        return await loop.run()

    def results(self, call: int) -> ToolResults:
        """The tool results the model was given in its ``call``-th call (from 0)."""
        last = self.client.calls[call].turns[-1]
        assert isinstance(last, ToolResults)
        return last

    def calls(self) -> list[tuple[str, str]]:
        return [(c.call.name, c.status) for step in self.journal.state.steps for c in step.calls]


async def test_a_text_answer_ends_the_run_at_once() -> None:
    rig = Rig("Hello!")
    result = await rig.run()
    assert (result.status, result.text, result.from_model) == ("done", "Hello!", True)
    assert result.tool_calls == 0 and result.digest is None
    assert rig.journal.state.model_calls == 1
    assert [s.name for s in rig.client.calls[0].options.tools or ()] == [
        "echo", "save", "slow", "broken", "pay",
    ]  # fmt: skip
    assert rig.client.calls[0].options.tool_choice == "auto"


async def test_one_tool_then_the_reply() -> None:
    rig = Rig(fake_tool_turn(("save", {"text": "Lives in Surat"})), "Done, Surat it is.")
    result = await rig.run()
    assert (result.status, result.text) == ("done", "Done, Surat it is.")
    assert rig.save.saved == ["Lives in Surat"]
    assert rig.calls() == [("save", "done")]
    assert result.digest == "Saved: Lives in Surat"
    assert result.reports == (Report("saved", "Lives in Surat"),)
    second = rig.client.calls[1].turns
    assert isinstance(second[-2], ModelTurn)  # the model's own turn goes back unchanged
    assert rig.results(1).results[0].payload == {"output": {"saved": "Lives in Surat"}}
    assert rig.journal.state.model_calls == 2


async def test_the_journal_keeps_only_redacted_arguments_apart_from_the_turn() -> None:
    rig = Rig(fake_tool_turn(("save", {"text": "Lives in Surat"})), "Done, Surat it is.")
    await rig.run()
    call = rig.journal.state.steps[0].calls[0]
    assert rig.save.keys == [call.key]
    assert Save().redact(TextArgs(text="Lives in Surat")) == {"chars": 14}


async def test_two_calls_in_one_answer_run_in_order() -> None:
    rig = Rig(
        fake_tool_turn(("echo", {"text": "a"}), ("save", {"text": "b"})),
        "Both done.",
    )
    result = await rig.run()
    assert rig.calls() == [("echo", "done"), ("save", "done")]
    assert [r.name for r in rig.results(1).results] == ["echo", "save"]
    assert result.tool_calls == 2
    assert result.checkable == ("a",)


async def test_invalid_arguments_go_back_to_the_model_and_nothing_runs() -> None:
    rig = Rig(fake_tool_turn(("save", {"text": "x" * 50})), "Sorry, too long.")
    result = await rig.run()
    assert rig.save.saved == []
    assert rig.calls() == [("save", "rejected")]
    error = rig.results(1).results[0].payload["error"]
    assert error["code"] == "invalid_arguments"
    assert error["detail"].startswith("text: ")
    assert result.text == "Sorry, too long."


async def test_an_unknown_tool_is_rejected() -> None:
    rig = Rig(fake_tool_turn(("set_reminder", {})), "I can't set reminders.")
    await rig.run()
    call = rig.journal.state.steps[0].calls[0]
    assert (call.status, call.risk) == ("rejected", "NONE")
    error = rig.results(1).results[0].payload["error"]
    assert error["code"] == "unknown_tool"
    assert "echo" in error["detail"]


async def test_an_irreversible_tool_is_refused_without_running() -> None:
    rig = Rig(fake_tool_turn(("pay", {})), "I can't do that here.")
    await rig.run()
    assert rig.pay.runs == 0
    assert rig.calls() == [("pay", "rejected")]
    assert rig.results(1).results[0].payload["error"]["code"] == "needs_approval_unavailable"


async def test_a_tool_that_takes_too_long_is_stopped() -> None:
    rig = Rig(fake_tool_turn(("slow", {})), "That took too long.")
    await rig.run()
    assert rig.calls() == [("slow", "failed")]
    assert rig.results(1).results[0].payload["error"]["code"] == "timeout"


async def test_a_failing_tool_is_reported_to_the_model(caplog: pytest.LogCaptureFixture) -> None:
    rig = Rig(fake_tool_turn(("broken", {})), "Something went wrong.")
    await rig.run()
    assert rig.calls() == [("broken", "failed")]
    assert rig.results(1).results[0].payload["error"]["code"] == "tool_error"
    assert "user's words" not in caplog.text


async def test_a_write_that_refuses_changes_nothing() -> None:
    rig = Rig(fake_tool_turn(("save", {"text": "1234567890"})), "I can't keep numbers.")
    result = await rig.run()
    assert rig.save.saved == []
    assert rig.calls() == [("save", "failed")]
    assert rig.results(1).results[0].payload["error"]["code"] == "long_number"
    assert result.digest is None and result.reports == ()


async def test_text_that_comes_with_tool_calls_is_not_the_reply() -> None:
    rig = Rig(fake_tool_turn(("echo", {"text": "a"}), text="Doing it now!"), "Done.")
    result = await rig.run()
    assert result.text == "Done."


async def test_the_last_call_has_no_tools_and_answers_in_text() -> None:
    rig = Rig(
        fake_tool_turn(("save", {"text": "one"})),
        fake_tool_turn(("save", {"text": "two"})),
        "Saved one and two; the rest was not done.",
    )
    result = await rig.run(Limits(max_model_calls=3))
    assert result.status == "step_limit"
    assert result.from_model
    last = rig.client.calls[2]
    assert last.options.tool_choice == "none"
    assert STEPS_USED_NOTE in (last.system or "")
    assert rig.save.saved == ["one", "two"]


async def test_tools_asked_for_at_the_last_call_end_with_the_fixed_text() -> None:
    rig = Rig(
        fake_tool_turn(("save", {"text": "one"})),
        fake_tool_turn(("save", {"text": "two"})),
    )
    result = await rig.run(Limits(max_model_calls=2))
    assert result.status == "step_limit"
    assert not result.from_model
    assert rig.save.saved == ["one"]  # the second answer's call never ran
    assert result.text == with_report(
        fallback_text("step_limit", "en"), [Report("saved", "one")], "en"
    )
    assert result.text.endswith("Saved: one")
    assert rig.journal.state.model_calls == 2


async def test_little_time_left_makes_the_next_call_the_last() -> None:
    rig = Rig(
        fake_tool_turn(("echo", {"text": "a"})),
        fake_tool_turn(("echo", {"text": "b"})),
        "Here is what I found.",
        seconds_per_call=40,
    )
    result = await rig.run(Limits(max_work_s=90, final_call_reserve_s=20))
    assert result.status == "time_limit" and result.from_model
    assert TIME_USED_NOTE in (rig.client.calls[2].system or "")
    assert rig.client.calls[2].options.tool_choice == "none"


async def test_no_time_left_ends_with_the_fixed_text() -> None:
    rig = Rig(
        fake_tool_turn(("save", {"text": "one"})),
        fake_tool_turn(("echo", {"text": "b"})),
        "never asked",
        seconds_per_call=50,
    )
    result = await rig.run(Limits(max_work_s=90, final_call_reserve_s=5))
    assert result.status == "time_limit" and not result.from_model
    assert result.text.startswith(fallback_text("time_limit", "en"))
    assert result.text.endswith("Saved: one")
    assert rig.calls() == [("save", "done"), ("echo", "failed")]  # out of time
    assert len(rig.client.calls) == 2


async def test_a_restarted_run_runs_only_the_calls_that_had_not_ended() -> None:
    rig = Rig(
        fake_tool_turn(("save", {"text": "one"}), ("save", {"text": "two"})),
        "Saved both.",
    )
    rig.save.lose_lock_on = "two"
    with pytest.raises(LockLost):
        await rig.run()
    assert rig.calls() == [("save", "done"), ("save", "pending")]
    result = await rig.run()  # the same journal, as a restarted worker finds it
    assert rig.save.saved == ["one", "two"]
    assert rig.calls() == [("save", "done"), ("save", "done")]
    assert result.text == "Saved both."
    assert len(rig.client.calls) == 2  # the tool turn was not asked for again
    assert rig.journal.state.model_calls == 2


class Clock(Tool[NoArgs]):
    name = "clock"
    description = "The time."
    args = NoArgs
    risk = "READ"

    async def run(self, ctx: ToolContext, args: NoArgs) -> ToolOutput:
        return ToolOutput(payload={"time": "9:05 AM"}, checkable=("9:05 AM",))


def clock_rig(*answers: FakeAnswer) -> Rig:
    rig = Rig(fake_tool_turn(("clock", {})), *answers)
    rig.registry = Registry([Clock(), Echo()])
    return rig


async def test_a_reply_with_a_made_up_time_is_written_again_once() -> None:
    rig = clock_rig("It's 9:15 AM.", "It's 9:05 AM.")
    result = await rig.run()
    assert result.text == "It's 9:05 AM."
    assert len(rig.client.calls) == 3
    again = rig.client.calls[2]
    assert "9:15 AM" in (again.system or "") and again.options.tool_choice == "none"


async def test_a_time_still_wrong_after_that_gets_the_tools_value_added() -> None:
    rig = clock_rig("It's 9:15 AM.", "It's 9:20 AM.")
    result = await rig.run()
    assert result.text == "It's 9:20 AM.\n\n(9:05 AM)"
    assert result.status == "done" and result.from_model
    assert len(rig.client.calls) == 3


async def test_times_are_not_checked_without_a_tool_call() -> None:
    rig = Rig("Meet at 9:15 AM.")
    result = await rig.run()
    assert result.text == "Meet at 9:15 AM."
    assert len(rig.client.calls) == 1


async def test_an_amount_without_a_tool_is_asked_again_then_never_sent() -> None:
    # Seen on 11 December 2026: three hotels with prices, invented without a search.
    rig = Rig("It costs ₹300.", "It costs ₹૩૦૦ only.")
    result = await rig.run()
    assert len(rig.client.calls) == 2
    assert "300" not in result.text and not result.from_model


async def test_an_amount_without_a_tool_put_right_is_sent() -> None:
    rig = Rig("It costs ₹300.", "Prices change; I can look it up for you.")
    result = await rig.run()
    assert result.text == "Prices change; I can look it up for you."
    assert result.from_model


async def test_the_users_own_numbers_may_be_quoted() -> None:
    rig = clock_rig("Your ₹300 note is fine; it's 9:05 AM.")
    rig.known_text = "I paid ₹300 today"
    result = await rig.run()
    assert len(rig.client.calls) == 2
    assert result.text == "Your ₹300 note is fine; it's 9:05 AM."


async def test_a_claim_without_the_tool_is_written_again_once() -> None:
    rig = Rig(
        "Maine save kar liya!", "Main yahan kuch save nahi karta, par batao kya chal raha hai."
    )
    result = await rig.run()
    assert result.text == "Main yahan kuch save nahi karta, par batao kya chal raha hai."
    assert len(rig.client.calls) == 2
    again = rig.client.calls[1]
    assert "saved or noted something" in (again.system or "")
    assert again.options.tool_choice == "none"


async def test_a_claim_made_again_is_never_sent() -> None:
    """Seen on 10 December 2026: a failed set_reminder, then "yaad dila dunga" twice."""
    rig = Rig("Theek hai, 9:30 PM par yaad dila dunga.", "Theek hai, yaad dila dunga.")
    result = await rig.run()
    assert len(rig.client.calls) == 2
    assert not result.from_model
    assert "yaad dila" not in result.text
    assert result.text == fallback_text("model_failure", "en")


async def test_a_denial_is_no_claim() -> None:
    rig = Rig("Aisi koi baat saved hi nahi thi.")
    await rig.run()
    assert len(rig.client.calls) == 1


async def test_errors_of_the_model_call_reach_the_caller() -> None:
    rig = Rig(fake_tool_turn(("echo", {"text": "a"})), RuntimeError("503"))
    with pytest.raises(RuntimeError):
        await rig.run()
    assert rig.calls() == [("echo", "done")]  # the journal keeps the run
