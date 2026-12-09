"""Where a run writes down what it does, before and after each step.

The loop only talks to a ``Journal``. ``MemoryJournal`` keeps everything in memory, for
the terminal chat, the evals and the tests; the worker's journal (``DbJournal``) keeps
it in ``agent_runs`` and ``tool_calls`` so a restarted worker carries on.

The rule both keep: a model turn and its calls are written down before any tool runs,
and a WRITE of ours commits its effect and its "done" together.
"""

from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, cast
from uuid import UUID

import asyncpg

from app.agent.registry import Report, ToolOutput
from app.db.pool import Connection
from app.db.repos.tool_calls import CallStatus, Risk
from app.integrations.base import ModelTurn, ToolCall, ToolResult

Settled = Literal["done", "failed", "rejected", "unknown"]


@dataclass(frozen=True)
class Outcome:
    """How a call ended. ``for_model`` is what the model is told; the rest is for code."""

    status: Settled
    for_model: dict[str, Any]
    error_code: str | None = None
    digest_line: str | None = None
    report: Report | None = None
    checkable: tuple[str, ...] = ()

    @classmethod
    def done(cls, output: ToolOutput) -> "Outcome":
        return cls(
            status="done",
            for_model={"output": output.payload},
            digest_line=output.digest_line,
            report=output.report,
            checkable=output.checkable,
        )

    @classmethod
    def error(
        cls, status: Literal["failed", "rejected", "unknown"], code: str, detail: str
    ) -> "Outcome":
        return cls(
            status=status, for_model={"error": {"code": code, "detail": detail}}, error_code=code
        )

    def to_json(self) -> dict[str, Any]:
        """For the journal row, so a restarted worker has it all."""
        return {
            "for_model": self.for_model,
            "digest_line": self.digest_line,
            "report": None
            if self.report is None
            else {"action": self.report.action, "detail": self.report.detail},
            "checkable": list(self.checkable),
        }

    @classmethod
    def from_json(cls, status: Settled, data: dict[str, Any], error_code: str | None) -> "Outcome":
        report = data.get("report")
        return cls(
            status=status,
            for_model=data["for_model"],
            error_code=error_code,
            digest_line=data.get("digest_line"),
            report=Report(report["action"], report["detail"]) if report else None,
            checkable=tuple(data.get("checkable", ())),
        )


@dataclass(frozen=True)
class NewCall:
    """A call the model asked for, checked by code: to run, or refused already."""

    call: ToolCall
    risk: Risk
    key: UUID
    args_redacted: dict[str, Any]
    refused: Outcome | None = None  # set when it is written down as rejected


@dataclass
class JournalCall:
    """A call as the journal has it. ``row_id`` is its row in the database, if any."""

    step: int
    position: int
    call: ToolCall
    risk: Risk
    key: UUID
    status: CallStatus
    outcome: Outcome | None = None
    row_id: int | None = None

    @property
    def settled(self) -> bool:
        return self.outcome is not None

    def result(self) -> ToolResult:
        assert self.outcome is not None, "only a settled call has a result"
        return ToolResult(call_id=self.call.id, name=self.call.name, payload=self.outcome.for_model)


@dataclass(frozen=True)
class Step:
    """One model turn that asked for tools, and its calls in the order asked."""

    turn: ModelTurn
    calls: list[JournalCall]


@dataclass
class RunState:
    """Where a run stands: what a restarted loop starts from."""

    model_calls: int = 0
    work_ms: int = 0
    steps: list[Step] = field(default_factory=list)


Effect = Callable[[Connection], Awaitable[Outcome]]


class Journal(Protocol):
    async def load(self) -> RunState:
        """The run so far (empty for a new run)."""
        ...

    async def count_answer(self, *, work_ms: int) -> None:
        """A model answer without tool calls: count it and its time."""
        ...

    async def add_step(self, turn: ModelTurn, calls: list[NewCall], *, work_ms: int) -> Step:
        """A model answer that asked for tools: its turn and all its calls, at once."""
        ...

    async def mark_started(self, call: JournalCall) -> None:
        """Before a call with an effect outside our database runs."""
        ...

    async def settle(self, call: JournalCall, outcome: Outcome, *, work_ms: int) -> None:
        """How a call ended, when nothing of ours had to change with it."""
        ...

    async def apply(
        self, call: JournalCall, effect: Effect, *, elapsed_ms: Callable[[], int]
    ) -> Outcome:
        """Run ``effect`` and record its outcome in the same transaction.

        ``elapsed_ms`` gives the call's working time so far, read once ``effect`` is
        done. If ``effect`` raises, nothing of it stays and the call is still pending.
        """
        ...


class MemoryJournal:
    """A journal in memory. With a pool, a WRITE runs in a plain transaction; without
    one, a WRITE gets no connection (for tools in tests that do not use it)."""

    def __init__(self, pool: asyncpg.Pool | None = None) -> None:
        self._pool = pool
        self.state = RunState()

    async def load(self) -> RunState:
        return self.state

    async def count_answer(self, *, work_ms: int) -> None:
        self.state.model_calls += 1
        self.state.work_ms += work_ms

    async def add_step(self, turn: ModelTurn, calls: list[NewCall], *, work_ms: int) -> Step:
        number = len(self.state.steps)
        step = Step(
            turn=turn,
            calls=[
                JournalCall(
                    step=number,
                    position=position,
                    call=new.call,
                    risk=new.risk,
                    key=new.key,
                    status="rejected" if new.refused else "pending",
                    outcome=new.refused,
                )
                for position, new in enumerate(calls)
            ],
        )
        self.state.steps.append(step)
        await self.count_answer(work_ms=work_ms)
        return step

    async def mark_started(self, call: JournalCall) -> None:
        call.status = "started"

    async def settle(self, call: JournalCall, outcome: Outcome, *, work_ms: int) -> None:
        call.status, call.outcome = outcome.status, outcome
        self.state.work_ms += work_ms

    async def apply(
        self, call: JournalCall, effect: Effect, *, elapsed_ms: Callable[[], int]
    ) -> Outcome:
        async with self._transaction() as conn:
            outcome = await effect(conn)
        await self.settle(call, outcome, work_ms=elapsed_ms())
        return outcome

    @asynccontextmanager
    async def _transaction(self) -> AsyncGenerator[Connection]:
        if self._pool is None:
            yield cast(Connection, None)
            return
        async with self._pool.acquire() as conn, conn.transaction():
            yield conn
