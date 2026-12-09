"""The run and its journal in the database (D5, D10): one open run per user, calls in
order, a call settles once, finishing empties what a restart needed, retention."""

from uuid import uuid4

import asyncpg
import pytest

from app.db.repos import agent_runs, tool_calls
from app.db.repos.tool_calls import NewCall
from tests.db.helpers import active_user, value

PROMPT = {"system": "SYSTEM", "history": [{"role": "user", "content": "kem cho"}]}
TURN = {"role": "model", "parts": [{"function_call": {"name": "list_known", "args": {}}}]}


def call(step: int, position: int, **fields: object) -> NewCall:
    values: dict[str, object] = {
        "step": step,
        "position": position,
        "call_id": f"call-{position}",
        "name": "list_known",
        "risk": "READ",
        "idem_key": uuid4(),
        "status": "pending",
        "args_redacted": {},
    }
    values.update(fields)
    return NewCall(**values)  # type: ignore[arg-type]


async def a_run(db: asyncpg.Connection, user_id: int) -> agent_runs.AgentRun:
    return await agent_runs.open_run(
        db, user_id=user_id, session_id=None, event_ids=[7, 8], prompt=PROMPT
    )


async def test_a_user_has_one_open_run_at_a_time(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    run = await a_run(db, user.id)
    assert run.status == "running" and run.event_ids == [7, 8] and run.prompt == PROMPT

    with pytest.raises(asyncpg.UniqueViolationError):
        await a_run(db, user.id)
    found = await agent_runs.open_for(db, user.id)
    assert found is not None and found.id == run.id


async def test_turns_are_kept_in_order_with_the_working_time(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    run = await a_run(db, user.id)

    assert await agent_runs.record_call(db, run.id, work_ms=1200, turn=TURN) == 0
    assert await agent_runs.record_call(db, run.id, work_ms=800, turn={"second": True}) == 1
    assert await agent_runs.record_call(db, run.id, work_ms=500) == -1  # the final text
    await agent_runs.add_work(db, run.id, work_ms=40)

    found = await agent_runs.open_for(db, user.id)
    assert found is not None
    assert found.turns == [TURN, {"second": True}]
    assert (found.model_calls, found.work_ms) == (3, 2540)


async def test_calls_are_written_down_in_order_and_settle_once(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    run = await a_run(db, user.id)
    rejected = call(
        0, 1, name="book_flight", risk="NONE", status="rejected",
        result={"error": "unknown_tool"}, error_code="unknown_tool",
    )  # fmt: skip
    first, second = await tool_calls.add(db, run.id, [call(0, 0), rejected])
    assert (first.status, first.settled) == ("pending", False)
    assert (second.status, second.settled, second.finished_at is not None) == (
        "rejected",
        True,
        True,
    )

    assert await tool_calls.settle(db, first.id, status="done", result={"facts": []})
    assert not await tool_calls.settle(db, first.id, status="failed", result={"error": "late"})
    assert not await tool_calls.mark_started(db, first.id)

    calls = await tool_calls.for_run(db, run.id)
    assert [(c.position, c.status, c.result) for c in calls] == [
        (0, "done", {"facts": []}),
        (1, "rejected", {"error": "unknown_tool"}),
    ]


async def test_an_outside_call_is_started_before_it_runs(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    run = await a_run(db, user.id)
    (pending,) = await tool_calls.add(db, run.id, [call(0, 0, risk="WRITE")])

    assert await tool_calls.mark_started(db, pending.id)
    assert await tool_calls.settle(db, pending.id, status="unknown", result={"error": "lost"})
    (settled,) = await tool_calls.for_run(db, run.id)
    assert settled.status == "unknown" and settled.started_at is not None


async def test_the_same_key_is_never_written_down_twice(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    run = await a_run(db, user.id)
    key = uuid4()
    await tool_calls.add(db, run.id, [call(0, 0, idem_key=key)])
    with pytest.raises(asyncpg.UniqueViolationError):
        await tool_calls.add(db, run.id, [call(1, 0, idem_key=key)])


async def test_finishing_keeps_the_digest_and_drops_the_rest(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    run = await a_run(db, user.id)
    await agent_runs.record_call(db, run.id, work_ms=100, turn=TURN)
    (done,) = await tool_calls.add(db, run.id, [call(0, 0)])
    await tool_calls.settle(db, done.id, status="done", result={"facts": ["Lives in Surat"]})

    assert await agent_runs.finish(db, run.id, status="done", digest="Listed 1 fact")
    assert not await agent_runs.finish(db, run.id, status="failed", digest=None)

    closed = await value(
        db, "SELECT row(status, digest, prompt, turns, finished_at IS NOT NULL)::text "
        "FROM agent_runs WHERE id = $1", run.id,
    )  # fmt: skip
    assert closed == '(done,"Listed 1 fact",,[],t)'
    assert await value(db, "SELECT result FROM tool_calls WHERE id = $1", done.id) is None
    assert await agent_runs.open_for(db, user.id) is None
    await a_run(db, user.id)  # the next run may open


async def test_a_run_cannot_finish_as_running(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    run = await a_run(db, user.id)
    with pytest.raises(ValueError):
        await agent_runs.finish(db, run.id, status="running", digest=None)


async def test_recent_digests_of_a_session_oldest_first(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    session_id = await value(
        db,
        "INSERT INTO sessions (user_id, started_at, last_message_at, close_after) "
        "VALUES ($1, now(), now(), now()) RETURNING id",
        user.id,
    )
    for n in range(4):
        run = await agent_runs.open_run(
            db, user_id=user.id, session_id=session_id, event_ids=[], prompt={}
        )
        await agent_runs.finish(db, run.id, status="done", digest=f"Saved fact {n}")
    assert await agent_runs.recent_digests(db, session_id, limit=3) == [
        "Saved fact 1",
        "Saved fact 2",
        "Saved fact 3",
    ]


async def test_old_finished_runs_are_deleted_with_their_calls(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    old = await a_run(db, user.id)
    await tool_calls.add(db, old.id, [call(0, 0)])
    await agent_runs.finish(db, old.id, status="done", digest=None)
    await db.execute(
        "UPDATE agent_runs SET finished_at = now() - interval '91 days', "
        "started_at = now() - interval '91 days' WHERE id = $1",
        old.id,
    )
    still_open = await a_run(db, user.id)
    await db.execute(
        "UPDATE agent_runs SET started_at = now() - interval '91 days' WHERE id = $1",
        still_open.id,
    )

    assert await agent_runs.delete_finished_older_than(db, days=90) == 1
    assert await value(db, "SELECT count(*) FROM tool_calls") == 0
    assert await agent_runs.open_for(db, user.id) is not None  # an open run is never deleted
