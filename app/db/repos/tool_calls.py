"""The ``tool_calls`` table: the journal of every tool call of a run.

A call is written down before it runs (``pending``), or as ``rejected`` when code
refused it. Then it is ``started`` (a tool with an outside effect, from Phase 4),
and finally ``done``, ``failed`` (certainly no effect) or ``unknown`` (an action that
may have happened and is never tried again). Arguments are kept only as the tool
redacted them.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

import asyncpg

from app.db.pool import Connection

Risk = Literal["READ", "NOTE", "WRITE", "IRREVERSIBLE", "NONE"]  # NONE: no such tool
CallStatus = Literal["pending", "started", "done", "failed", "rejected", "unknown"]
SETTLED: frozenset[CallStatus] = frozenset({"done", "failed", "rejected", "unknown"})

_COLUMNS = (
    "id, run_id, step, position, call_id, name, risk, idem_key, status, args_redacted, "
    "result, error_code, created_at, started_at, finished_at"
)


@dataclass(frozen=True)
class NewCall:
    """A call to write down: ``pending``, or ``rejected`` with its result."""

    step: int
    position: int
    call_id: str
    name: str
    risk: Risk
    idem_key: UUID
    status: Literal["pending", "rejected"]
    args_redacted: dict[str, Any]
    result: dict[str, Any] | None = None
    error_code: str | None = None


@dataclass(frozen=True)
class ToolCallRow:
    id: int
    run_id: int
    step: int
    position: int
    call_id: str
    name: str
    risk: Risk
    idem_key: UUID
    status: CallStatus
    args_redacted: dict[str, Any]
    result: dict[str, Any] | None
    error_code: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None

    @property
    def settled(self) -> bool:
        return self.status in SETTLED


def _call(row: asyncpg.Record) -> ToolCallRow:
    return ToolCallRow(**dict(row))


async def add(conn: Connection, run_id: int, calls: Sequence[NewCall]) -> list[ToolCallRow]:
    """Write down the calls of one model turn, in order."""
    added: list[ToolCallRow] = []
    for call in calls:
        row = await conn.fetchrow(
            f"""
            INSERT INTO tool_calls (run_id, step, position, call_id, name, risk, idem_key,
                                    status, args_redacted, result, error_code, finished_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11,
                    CASE WHEN $8 = 'rejected' THEN now() END)
            RETURNING {_COLUMNS}
            """,
            run_id,
            call.step,
            call.position,
            call.call_id,
            call.name,
            call.risk,
            call.idem_key,
            call.status,
            call.args_redacted,
            call.result,
            call.error_code,
        )
        assert row is not None  # an insert always returns its row
        added.append(_call(row))
    return added


async def for_run(conn: Connection, run_id: int) -> list[ToolCallRow]:
    """The run's calls in the order they were asked for."""
    rows = await conn.fetch(
        f"SELECT {_COLUMNS} FROM tool_calls WHERE run_id = $1 ORDER BY step, position", run_id
    )
    return [_call(row) for row in rows]


async def mark_started(conn: Connection, call_id: int) -> bool:
    """Before a tool with an outside effect starts. False if the call is not pending."""
    result = await conn.execute(
        "UPDATE tool_calls SET status = 'started', started_at = now() "
        "WHERE id = $1 AND status = 'pending'",
        call_id,
    )
    return result == "UPDATE 1"


async def settle(
    conn: Connection,
    call_id: int,
    *,
    status: Literal["done", "failed", "unknown"],
    result: dict[str, Any],
    error_code: str | None = None,
) -> bool:
    """Record how a call ended. False if it had already ended: then nothing changes."""
    updated = await conn.execute(
        """
        UPDATE tool_calls
        SET status = $2, result = $3, error_code = $4, finished_at = now(),
            started_at = coalesce(started_at, now())
        WHERE id = $1 AND status IN ('pending', 'started')
        """,
        call_id,
        status,
        result,
        error_code,
    )
    return updated == "UPDATE 1"
