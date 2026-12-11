"""The ``agent_runs`` table: one run of the agent loop for a batch of a user's messages.

A run is open (``running``) until its reply is saved. While open it keeps the prompt
it began with and the model's turns, so a restarted worker carries on where it
stopped; both are emptied when it finishes. Only the worker that holds the user's
lock writes here, inside a fenced transaction.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, cast

import asyncpg

from app.db.pool import Connection

RunStatus = Literal["running", "done", "step_limit", "time_limit", "failed"]
MAX_DIGEST_CHARS = 800

_COLUMNS = (
    "id, user_id, session_id, event_ids, status, model_calls, work_ms, prompt, turns, "
    "digest, started_at, finished_at, task_id"
)


@dataclass(frozen=True)
class AgentRun:
    id: int
    user_id: int
    session_id: int | None
    event_ids: list[int]  # the inbox entries it answers
    status: RunStatus
    model_calls: int  # model answers written to the journal
    work_ms: int  # working time so far
    prompt: dict[str, Any] | None  # what it began with; None once finished
    turns: list[dict[str, Any]]  # the model's turns that asked for tools
    digest: str | None  # what its tools did, for the next turns
    started_at: datetime
    finished_at: datetime | None
    task_id: int | None = None  # the task the run woke for (Phase 6)


def _run(row: asyncpg.Record) -> AgentRun:
    values = dict(row)
    values["event_ids"] = list(values["event_ids"])
    return AgentRun(**values)


async def open_run(
    conn: Connection,
    *,
    user_id: int,
    session_id: int | None,
    event_ids: Sequence[int],
    prompt: dict[str, Any],
    task_id: int | None = None,
) -> AgentRun:
    """Start a run. A user has at most one open run (a unique index says so)."""
    row = await conn.fetchrow(
        f"""
        INSERT INTO agent_runs (user_id, session_id, event_ids, prompt, task_id)
        VALUES ($1, $2, $3, $4, $5)
        RETURNING {_COLUMNS}
        """,
        user_id,
        session_id,
        list(event_ids),
        prompt,
        task_id,
    )
    assert row is not None  # an insert always returns its row
    return _run(row)


async def open_for(conn: Connection, user_id: int) -> AgentRun | None:
    """The user's open run, if a turn stopped in the middle of one."""
    row = await conn.fetchrow(
        f"SELECT {_COLUMNS} FROM agent_runs WHERE user_id = $1 AND status = 'running'", user_id
    )
    return _run(row) if row else None


async def drop_if_empty(conn: Connection, run_id: int) -> bool:
    """Delete an open run that never asked for a tool: it holds nothing worth keeping,
    and a new run can then answer every message that waits now."""
    result = await conn.execute(
        "DELETE FROM agent_runs WHERE id = $1 AND status = 'running' AND turns = '[]'", run_id
    )
    return result == "DELETE 1"


async def record_call(
    conn: Connection, run_id: int, *, work_ms: int, turn: dict[str, Any] | None = None
) -> int:
    """Count one model answer and its working time; keep its turn when it asked for
    tools. Returns the number of the turn (its step), or -1 when none was kept."""
    step = await conn.fetchval(
        """
        UPDATE agent_runs
        SET model_calls = model_calls + 1,
            work_ms = work_ms + $2,
            turns = CASE WHEN $3::jsonb IS NULL THEN turns
                         ELSE turns || jsonb_build_array($3::jsonb) END
        WHERE id = $1 AND status = 'running'
        RETURNING CASE WHEN $3::jsonb IS NULL THEN -1
                       ELSE jsonb_array_length(turns) - 1 END
        """,
        run_id,
        work_ms,
        turn,
    )
    if step is None:
        raise LookupError(f"run {run_id} is not open")
    return cast(int, step)


async def add_work(conn: Connection, run_id: int, *, work_ms: int) -> None:
    """Working time spent outside a model call (tools)."""
    await conn.execute(
        "UPDATE agent_runs SET work_ms = work_ms + $2 WHERE id = $1 AND status = 'running'",
        run_id,
        work_ms,
    )


async def finish(
    conn: Connection,
    run_id: int,
    *,
    status: RunStatus,
    digest: str | None,
    read_outside: bool = False,
) -> bool:
    """Close the run: keep its digest and whether it read outside content, drop the
    prompt, the turns and what the tools returned. False if it was not open."""
    if status == "running":
        raise ValueError("a run finishes with a final status")
    if digest is not None:
        digest = digest[:MAX_DIGEST_CHARS]
    closed = await conn.fetchval(
        """
        WITH closed AS (
            UPDATE agent_runs
            SET status = $2, digest = $3, read_outside = $4, finished_at = now(),
                prompt = NULL, turns = '[]'
            WHERE id = $1 AND status = 'running'
            RETURNING id
        ), cleared AS (
            UPDATE tool_calls SET result = NULL WHERE run_id IN (SELECT id FROM closed)
        )
        SELECT count(*) FROM closed
        """,
        run_id,
        status,
        digest,
        read_outside,
    )
    return closed == 1


async def recent_digests(conn: Connection, session_id: int, *, limit: int) -> list[str]:
    """The digests of the session's latest finished runs, oldest first."""
    rows = await conn.fetch(
        """
        SELECT digest FROM (
            SELECT id, digest FROM agent_runs
            WHERE session_id = $1 AND status <> 'running' AND digest IS NOT NULL
            ORDER BY id DESC LIMIT $2
        ) latest ORDER BY id
        """,
        session_id,
        limit,
    )
    return [row["digest"] for row in rows]


async def delete_finished_older_than(conn: Connection, *, days: int) -> int:
    """Delete finished runs, and their journal, older than ``days``."""
    result = await conn.execute(
        "DELETE FROM agent_runs WHERE finished_at < now() - make_interval(days => $1)", days
    )
    return int(result.split()[-1])
