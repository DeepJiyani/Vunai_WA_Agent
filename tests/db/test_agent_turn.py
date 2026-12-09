"""Turns that go through the agent loop, against Postgres (D5 to D8).

A test tool ``set_name`` appends to the user's display name, so a call that ran twice
shows up as the text written twice.
"""

import dataclasses
from typing import Any

import asyncpg
import pytest
from pydantic import BaseModel

from app.agent.digest import with_report
from app.agent.registry import Registry, Report, Tool, ToolContext, ToolOutput
from app.agent.tools.clock import CurrentTime
from app.core.exceptions import GeminiIntegrationError
from app.db.pool import Connection
from app.db.repos.conversations import Claim, LockLost
from app.integrations.base import ModelTurn, ToolResults
from app.integrations.fake_client import FakeAnswer, FakeClient, fake_tool_turn
from app.messaging.fallbacks import fallback_text
from app.worker import model_call
from app.worker.turn import run_turn
from tests.db.helpers import active_user, row, take_lock, value
from tests.support.chat import incoming, turn_deps
from tests.support.fakes import FakeSender, HookedModel

PHONE = "919800000002"


class NameArgs(BaseModel):
    text: str


class SetName(Tool[NameArgs]):
    name = "set_name"
    description = "Adds to the user's name."
    args = NameArgs
    risk = "WRITE"
    transactional = True

    def __init__(self) -> None:
        self.lose_lock_once = False

    def redact(self, args: NameArgs) -> dict[str, Any]:
        return {"chars": len(args.text)}

    async def apply(self, conn: Connection, ctx: ToolContext, args: NameArgs) -> ToolOutput:
        await conn.execute(
            "UPDATE users SET display_name = coalesce(display_name, '') || $2 || ';' WHERE id = $1",
            ctx.user_id,
            args.text,
        )
        if self.lose_lock_once:  # after the write, before the commit
            self.lose_lock_once = False
            raise LockLost(Claim(user_id=ctx.user_id, token=0, lease_seconds=60))
        return ToolOutput(
            payload={"name": args.text},
            digest_line=f"Named: {args.text}",
            report=Report("saved", args.text),
        )


@pytest.fixture(autouse=True)
def no_wait_between_model_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(model_call, "RETRY_BASE_DELAY_S", 0.0)


def busy() -> GeminiIntegrationError:
    return GeminiIntegrationError("The model is overloaded.", status_code=503)


class Rig:
    def __init__(self, db: asyncpg.Connection, pool: asyncpg.Pool, *answers: FakeAnswer) -> None:
        self.db, self.pool = db, pool
        self.model: FakeClient = HookedModel(answers)
        self.sender = FakeSender()
        self.tool = SetName()

    async def turn(self, user_id: int) -> float:
        claim = await take_lock(self.db, user_id)
        deps = turn_deps(self.pool, self.sender, self.model)
        deps = dataclasses.replace(deps, registry=Registry([self.tool, CurrentTime()]))
        return await run_turn(deps, claim)

    def bodies(self) -> list[str]:
        return [sent.body for sent in self.sender.sent]

    async def name(self, user_id: int) -> str | None:
        return await value(self.db, "SELECT display_name FROM users WHERE id = $1", user_id)

    async def calls(self) -> list[tuple[str, str]]:
        rows = await self.db.fetch("SELECT name, status FROM tool_calls ORDER BY step, position")
        return [(r["name"], r["status"]) for r in rows]


async def test_a_turn_with_a_tool_journals_it_and_closes_the_run_with_the_draft(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "call me Asha")
    rig = Rig(db, worker_pool, fake_tool_turn(("set_name", {"text": "Asha"})), "Done, Asha!")

    assert await rig.turn(user.id) == 0

    assert rig.bodies() == ["Done, Asha!"]
    assert await rig.name(user.id) == "Asha;"
    call = await row(db, "SELECT * FROM tool_calls")
    assert (call["name"], call["risk"], call["status"]) == ("set_name", "WRITE", "done")
    assert call["args_redacted"] == {"chars": 4}  # the text itself is not kept
    assert call["result"] is None  # wiped when the run finished
    run = await row(db, "SELECT * FROM agent_runs")
    assert run["status"] == "done" and run["finished_at"] is not None
    assert run["model_calls"] == 2
    assert run["digest"] == "Named: Asha"
    assert run["prompt"] is None and run["turns"] == []
    # The second call carried the model's turn and the result back.
    turns = rig.model.calls[1].turns
    assert isinstance(turns[-2], ModelTurn) and isinstance(turns[-1], ToolResults)
    assert turns[-1].results[0].payload == {"output": {"name": "Asha"}}


async def test_plain_chat_is_one_call_and_a_run_without_tools(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "kem cho")
    rig = Rig(db, worker_pool, "Majama!")
    await rig.turn(user.id)
    assert rig.bodies() == ["Majama!"]
    assert len(rig.model.calls) == 1
    names = [spec.name for spec in rig.model.calls[0].options.tools or ()]
    assert names == ["set_name", "current_time"]
    run = await row(db, "SELECT status, model_calls, digest FROM agent_runs")
    assert tuple(run) == ("done", 1, None)
    assert await rig.calls() == []


async def test_a_run_that_lost_its_lock_inside_a_write_runs_the_write_once(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "call me Asha")
    rig = Rig(db, worker_pool, fake_tool_turn(("set_name", {"text": "Asha"})), "Done, Asha!")
    rig.tool.lose_lock_once = True

    with pytest.raises(LockLost):
        await rig.turn(user.id)
    assert await rig.name(user.id) is None  # rolled back with the journal row
    assert await rig.calls() == [("set_name", "pending")]
    assert rig.bodies() == []

    await rig.turn(user.id)  # the next worker: the turn is not asked for again
    assert await rig.name(user.id) == "Asha;"
    assert await rig.calls() == [("set_name", "done")]
    assert rig.bodies() == ["Done, Asha!"]
    assert len(rig.model.calls) == 2


async def test_a_run_whose_model_is_overloaded_after_a_write_carries_on_later(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "call me Asha")
    rig = Rig(
        db,
        worker_pool,
        fake_tool_turn(("set_name", {"text": "Asha"})),
        busy(),
        busy(),
        busy(),
        "Done, Asha!",
    )
    assert await rig.turn(user.id) == 30
    assert await rig.calls() == [("set_name", "done")]
    assert await value(db, "SELECT status FROM agent_runs") == "running"
    await incoming(worker_pool, PHONE, "and my city is Surat")  # waits for its own turn

    assert await rig.turn(user.id) == 0
    assert rig.bodies() == ["Done, Asha!"]
    assert await rig.name(user.id) == "Asha;"
    last = rig.model.calls[-1]
    assert [m.content for m in last.messages] == ["call me Asha"]  # the frozen prompt
    assert await value(db, "SELECT status FROM agent_runs") == "done"
    assert await value(db, "SELECT count(*) FROM events WHERE processed_at IS NULL") == 1


async def test_a_failed_run_tells_the_user_what_was_saved(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "call me Asha")
    rig = Rig(db, worker_pool, fake_tool_turn(("set_name", {"text": "Asha"})), *[busy()] * 5)

    assert await rig.turn(user.id) == 30
    assert await rig.turn(user.id) == 90
    assert await rig.turn(user.id) == 0  # the third turn gives up

    expected = with_report(fallback_text("model_failure", "en"), [Report("saved", "Asha")], "en")
    assert rig.bodies() == [expected]
    assert await rig.name(user.id) == "Asha;"
    run = await row(db, "SELECT status, digest FROM agent_runs")
    assert tuple(run) == ("failed", "Named: Asha")


async def test_a_run_that_lost_its_lock_at_the_last_call_is_finished_by_the_next_worker(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "call me Asha")
    rig = Rig(db, worker_pool, fake_tool_turn(("set_name", {"text": "Asha"})), "Done!", "Done!")
    model = rig.model
    assert isinstance(model, HookedModel)

    async def steal_on_second_call() -> None:
        if len(model.calls) == 1:
            await take_lock(db, user.id)

    model.during_call = steal_on_second_call
    with pytest.raises(LockLost):
        await rig.turn(user.id)
    assert rig.bodies() == []
    assert await value(db, "SELECT status FROM agent_runs") == "running"

    model.during_call = None
    await rig.turn(user.id)
    assert rig.bodies() == ["Done!"]
    assert await rig.name(user.id) == "Asha;"
    assert await rig.calls() == [("set_name", "done")]


async def test_the_next_turn_sees_what_the_tools_did(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "call me Asha")
    rig = Rig(db, worker_pool, fake_tool_turn(("set_name", {"text": "Asha"})), "Done!", "Sure.")
    await rig.turn(user.id)
    await incoming(worker_pool, PHONE, "what did you just do?")
    await rig.turn(user.id)

    system = rig.model.calls[-1].system or ""
    assert "What your tools did earlier in this conversation:\n- Named: Asha" in system
    assert "What your tools did" not in (rig.model.calls[0].system or "")


async def test_delete_my_data_removes_runs_and_calls(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "call me Asha")
    rig = Rig(db, worker_pool, fake_tool_turn(("set_name", {"text": "Asha"})), "Done!")
    await rig.turn(user.id)
    await db.execute("DELETE FROM users WHERE id = $1", user.id)
    assert await value(db, "SELECT count(*) FROM agent_runs") == 0
    assert await value(db, "SELECT count(*) FROM tool_calls") == 0
