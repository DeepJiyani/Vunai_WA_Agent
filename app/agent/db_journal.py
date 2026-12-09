"""The worker's journal: ``agent_runs`` and ``tool_calls``, written only while the
worker holds the user's lock.

Every write is a fenced transaction, so a worker that lost the lock writes nothing
more, and the next worker loads the run exactly as it was left. The model's turn keeps
the raw arguments of its calls ("calls"), so they never need to be stored elsewhere;
the turn is emptied when the run finishes.
"""

from collections.abc import Callable
from typing import Any, cast

import asyncpg

from app.agent.journal import Effect, JournalCall, NewCall, Outcome, RunState, Settled, Step
from app.db.pool import Connection
from app.db.repos import agent_runs, conversations, tool_calls
from app.db.repos.conversations import Claim
from app.integrations.base import ModelTurn, ToolCall


def turn_entry(turn: ModelTurn, calls: list[NewCall]) -> dict[str, Any]:
    """A model turn as ``agent_runs.turns`` keeps it."""
    return {
        "provider": turn.provider,
        "data": turn.data,
        "calls": [{"id": c.call.id, "name": c.call.name, "args": c.call.args} for c in calls],
    }


def steps_of(turns: list[dict[str, Any]], rows: list[tool_calls.ToolCallRow]) -> list[Step]:
    """The run's steps from its turns and its journal rows."""
    steps = [Step(turn=ModelTurn(entry["provider"], entry["data"]), calls=[]) for entry in turns]
    for row in rows:
        asked = turns[row.step]["calls"][row.position]
        outcome = None
        if row.settled:
            if row.result is None:
                raise ValueError(f"tool call {row.id} ended without a result")
            status = cast(Settled, row.status)  # row.settled says it is one of them
            outcome = Outcome.from_json(status, row.result, row.error_code)
        steps[row.step].calls.append(
            JournalCall(
                step=row.step,
                position=row.position,
                call=ToolCall(asked["id"], asked["name"], asked["args"]),
                risk=row.risk,
                key=row.idem_key,
                status=row.status,
                outcome=outcome,
                row_id=row.id,
            )
        )
    return steps


class DbJournal:
    def __init__(self, pool: asyncpg.Pool, claim: Claim, run_id: int) -> None:
        self._pool = pool
        self._claim = claim
        self._run_id = run_id

    async def load(self) -> RunState:
        async with self._pool.acquire() as conn:
            run = await agent_runs.open_for(conn, self._claim.user_id)
            if run is None or run.id != self._run_id:
                raise LookupError(f"run {self._run_id} is not open")
            rows = await tool_calls.for_run(conn, self._run_id)
        return RunState(
            model_calls=run.model_calls, work_ms=run.work_ms, steps=steps_of(run.turns, rows)
        )

    async def count_answer(self, *, work_ms: int) -> None:
        async with conversations.fenced(self._pool, self._claim) as (conn, _):
            await agent_runs.record_call(conn, self._run_id, work_ms=work_ms)

    async def add_step(self, turn: ModelTurn, calls: list[NewCall], *, work_ms: int) -> Step:
        async with conversations.fenced(self._pool, self._claim) as (conn, _):
            number = await agent_runs.record_call(
                conn, self._run_id, work_ms=work_ms, turn=turn_entry(turn, calls)
            )
            rows = await tool_calls.add(
                conn,
                self._run_id,
                [
                    tool_calls.NewCall(
                        step=number,
                        position=position,
                        call_id=new.call.id,
                        name=new.call.name,
                        risk=new.risk,
                        idem_key=new.key,
                        status="rejected" if new.refused else "pending",
                        args_redacted=new.args_redacted,
                        result=new.refused.to_json() if new.refused else None,
                        error_code=new.refused.error_code if new.refused else None,
                    )
                    for position, new in enumerate(calls)
                ],
            )
        return Step(
            turn=turn,
            calls=[
                JournalCall(
                    step=number,
                    position=row.position,
                    call=new.call,
                    risk=new.risk,
                    key=new.key,
                    status=row.status,
                    outcome=new.refused,
                    row_id=row.id,
                )
                for row, new in zip(rows, calls, strict=True)
            ],
        )

    async def mark_started(self, call: JournalCall) -> None:
        async with conversations.fenced(self._pool, self._claim) as (conn, _):
            if not await tool_calls.mark_started(conn, _row(call)):
                raise RuntimeError(f"tool call {call.row_id} was not pending")
        call.status = "started"

    async def settle(self, call: JournalCall, outcome: Outcome, *, work_ms: int) -> None:
        async with conversations.fenced(self._pool, self._claim) as (conn, _):
            await self._settle(conn, call, outcome, work_ms=work_ms)
        call.status, call.outcome = outcome.status, outcome

    async def apply(
        self, call: JournalCall, effect: Effect, *, elapsed_ms: Callable[[], int]
    ) -> Outcome:
        async with conversations.fenced(self._pool, self._claim) as (conn, _):
            outcome = await effect(conn)
            await self._settle(conn, call, outcome, work_ms=elapsed_ms())
        call.status, call.outcome = outcome.status, outcome
        return outcome

    async def _settle(
        self, conn: Connection, call: JournalCall, outcome: Outcome, *, work_ms: int
    ) -> None:
        if outcome.status == "rejected":
            raise ValueError("a rejected call is written down as such, never settled")
        settled = await tool_calls.settle(
            conn,
            _row(call),
            status=outcome.status,
            result=outcome.to_json(),
            error_code=outcome.error_code,
        )
        if not settled:  # rolls the effect back with it
            raise RuntimeError(f"tool call {call.row_id} had already ended")
        await agent_runs.add_work(conn, self._run_id, work_ms=work_ms)


def _row(call: JournalCall) -> int:
    if call.row_id is None:
        raise ValueError("a call of the database journal has a row")
    return call.row_id


async def done_outcomes(conn: Connection, run_id: int) -> list[Outcome]:
    """What the run's finished calls did, in the order asked (for a run that ends
    without the loop: its digest, and the report of what happened)."""
    outcomes: list[Outcome] = []
    for row in await tool_calls.for_run(conn, run_id):
        if row.status == "done" and row.result is not None:
            outcomes.append(Outcome.from_json("done", row.result, row.error_code))
    return outcomes
