"""The ``tasks``, ``task_steps`` and ``pending_inputs`` tables.

A task is written by the task tools in the fenced transaction of the run that calls
them; which status changes are legal is decided in ``app/tasks/states.py``, never
here. The runs that work on a task carry its ID, and its model calls are theirs.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, cast
from uuid import UUID

import asyncpg

from app.db.pool import Connection

Status = Literal[
    "active",
    "waiting_user",
    "waiting_time",
    "waiting_approval",
    "waiting_browser",
    "done",
    "failed",
    "cancelled",
]
FINISHED: tuple[Status, ...] = ("done", "failed", "cancelled")
StepStatus = Literal["open", "done", "skipped"]
InputKind = Literal["choice", "text", "code"]

_COLUMNS = (
    "id, user_id, goal, done_when, status, result, evidence, fail_reason, follow_up_note, "
    "from_outside, last_progress_at, created_at, expires_at, finished_at"
)
_INPUT_COLUMNS = (
    "id, user_id, task_id, kind, question, options, outbound_id, status, answer, "
    "created_at, expires_at, vault_item_id"
)


@dataclass(frozen=True)
class Task:
    id: int
    user_id: int
    goal: str
    done_when: str
    status: Status
    result: str | None
    evidence: list[Any] | None
    fail_reason: str | None
    follow_up_note: str | None
    from_outside: bool
    last_progress_at: datetime | None
    created_at: datetime
    expires_at: datetime
    finished_at: datetime | None

    @property
    def finished(self) -> bool:
        return self.status in FINISHED


@dataclass(frozen=True)
class Step:
    n: int
    text: str
    status: StepStatus
    evidence: str | None


@dataclass(frozen=True)
class Input:
    id: int
    user_id: int
    task_id: int
    kind: InputKind
    question: str
    options: list[str] | None
    outbound_id: int | None
    status: str
    answer: str | None
    created_at: datetime
    expires_at: datetime
    vault_item_id: UUID | None = None


def _task(row: asyncpg.Record) -> Task:
    return Task(**dict(row))


def _input(row: asyncpg.Record) -> Input:
    return Input(**dict(row))


async def add(
    conn: Connection,
    *,
    user_id: int,
    goal: str,
    done_when: str,
    steps: Sequence[str],
    expires_at: datetime,
    tool_key: UUID | None,
    from_outside: bool = False,
) -> Task:
    row = await conn.fetchrow(
        f"""
        INSERT INTO tasks (user_id, goal, done_when, expires_at, tool_key, from_outside)
        VALUES ($1, $2, $3, $4, $5, $6)
        RETURNING {_COLUMNS}
        """,
        user_id,
        goal,
        done_when,
        expires_at,
        tool_key,
        from_outside,
    )
    assert row is not None
    await conn.executemany(
        "INSERT INTO task_steps (task_id, n, text) VALUES ($1, $2, $3)",
        [(row["id"], n, text) for n, text in enumerate(steps, start=1)],
    )
    return _task(row)


async def get(
    conn: Connection, task_id: int, *, user_id: int | None = None, lock: bool = False
) -> Task | None:
    row = await conn.fetchrow(
        f"""
        SELECT {_COLUMNS} FROM tasks
        WHERE id = $1 AND ($2::bigint IS NULL OR user_id = $2)
        {"FOR UPDATE" if lock else ""}
        """,
        task_id,
        user_id,
    )
    return _task(row) if row else None


async def steps(conn: Connection, task_id: int) -> list[Step]:
    rows = await conn.fetch(
        "SELECT n, text, status, evidence FROM task_steps WHERE task_id = $1 ORDER BY n", task_id
    )
    return [Step(r["n"], r["text"], cast(StepStatus, r["status"]), r["evidence"]) for r in rows]


async def open_for_user(conn: Connection, user_id: int) -> list[Task]:
    """The user's open tasks, newest first."""
    rows = await conn.fetch(
        f"""
        SELECT {_COLUMNS} FROM tasks
        WHERE user_id = $1 AND status NOT IN ('done', 'failed', 'cancelled')
        ORDER BY id DESC
        """,
        user_id,
    )
    return [_task(r) for r in rows]


async def recent_for_user(conn: Connection, user_id: int, *, limit: int = 10) -> list[Task]:
    rows = await conn.fetch(
        f"SELECT {_COLUMNS} FROM tasks WHERE user_id = $1 ORDER BY id DESC LIMIT $2",
        user_id,
        limit,
    )
    return [_task(r) for r in rows]


async def set_status(conn: Connection, task_id: int, status: Status) -> None:
    """A status that is not an end (``finish`` ends a task)."""
    await conn.execute(
        "UPDATE tasks SET status = $2, updated_at = now() WHERE id = $1", task_id, status
    )


async def finish(
    conn: Connection,
    task_id: int,
    status: Literal["done", "failed", "cancelled"],
    *,
    result: str | None = None,
    evidence: list[Any] | None = None,
    fail_reason: str | None = None,
) -> None:
    await conn.execute(
        """
        UPDATE tasks
        SET status = $2, result = COALESCE($3, result), evidence = COALESCE($4, evidence),
            fail_reason = $5, finished_at = now(), updated_at = now()
        WHERE id = $1
        """,
        task_id,
        status,
        result,
        evidence,
        fail_reason,
    )


async def mark_outside(conn: Connection, task_id: int) -> None:
    await conn.execute(
        "UPDATE tasks SET from_outside = true, updated_at = now() WHERE id = $1", task_id
    )


async def set_follow_up(conn: Connection, task_id: int, note: str | None) -> None:
    await conn.execute(
        "UPDATE tasks SET follow_up_note = $2, updated_at = now() WHERE id = $1", task_id, note
    )


async def mark_progress(conn: Connection, task_id: int) -> None:
    await conn.execute("UPDATE tasks SET last_progress_at = now() WHERE id = $1", task_id)


async def replan(conn: Connection, task_id: int, new_steps: Sequence[str]) -> list[Step]:
    """Keep the done and skipped steps; the open ones are replaced by ``new_steps``,
    numbered after the kept ones."""
    await conn.execute("DELETE FROM task_steps WHERE task_id = $1 AND status = 'open'", task_id)
    kept = await steps(conn, task_id)
    await conn.execute(
        """
        UPDATE task_steps s SET n = k.new_n
        FROM (SELECT n, row_number() OVER (ORDER BY n) + 100 AS new_n
              FROM task_steps WHERE task_id = $1) k
        WHERE s.task_id = $1 AND s.n = k.n
        """,
        task_id,
    )
    await conn.execute("UPDATE task_steps SET n = n - 100 WHERE task_id = $1", task_id)
    start = len(kept) + 1
    await conn.executemany(
        "INSERT INTO task_steps (task_id, n, text) VALUES ($1, $2, $3)",
        [(task_id, n, text) for n, text in enumerate(new_steps, start=start)],
    )
    return await steps(conn, task_id)


async def mark_step(
    conn: Connection, task_id: int, n: int, status: Literal["done", "skipped"], evidence: str
) -> bool:
    """Mark an open step; False if there is no such open step."""
    result = await conn.execute(
        """
        UPDATE task_steps SET status = $3, evidence = $4, done_at = now()
        WHERE task_id = $1 AND n = $2 AND status = 'open'
        """,
        task_id,
        n,
        status,
        evidence,
    )
    return result == "UPDATE 1"


async def model_calls(conn: Connection, task_id: int) -> int:
    """The model calls of the runs that worked on the task."""
    value = await conn.fetchval(
        "SELECT COALESCE(sum(model_calls), 0) FROM agent_runs WHERE task_id = $1", task_id
    )
    return int(value or 0)


async def due_to_expire(conn: Connection, user_id: int, now: datetime) -> list[Task]:
    rows = await conn.fetch(
        f"""
        SELECT {_COLUMNS} FROM tasks
        WHERE user_id = $1 AND status NOT IN ('done', 'failed', 'cancelled') AND expires_at <= $2
        """,
        user_id,
        now,
    )
    return [_task(r) for r in rows]


async def delete_finished_older_than(conn: Connection, *, days: int) -> int:
    """Retention: finished tasks go with their steps, approvals and questions."""
    result = await conn.execute(
        "DELETE FROM tasks WHERE finished_at < now() - make_interval(days => $1)", days
    )
    return int(result.split()[-1])


# -- questions a task waits on -----------------------------------------------------------


async def add_input(
    conn: Connection,
    *,
    user_id: int,
    task_id: int,
    kind: InputKind,
    question: str,
    options: Sequence[str] | None,
    expires_at: datetime,
) -> Input:
    row = await conn.fetchrow(
        f"""
        INSERT INTO pending_inputs (user_id, task_id, kind, question, options, expires_at)
        VALUES ($1, $2, $3, $4, $5, $6)
        RETURNING {_INPUT_COLUMNS}
        """,
        user_id,
        task_id,
        kind,
        question,
        list(options) if options else None,
        expires_at,
    )
    assert row is not None
    return _input(row)


async def get_input(
    conn: Connection, input_id: int, *, user_id: int, lock: bool = False
) -> Input | None:
    row = await conn.fetchrow(
        f"""
        SELECT {_INPUT_COLUMNS} FROM pending_inputs WHERE id = $1 AND user_id = $2
        {"FOR UPDATE" if lock else ""}
        """,
        input_id,
        user_id,
    )
    return _input(row) if row else None


async def waiting_inputs(conn: Connection, user_id: int) -> list[Input]:
    rows = await conn.fetch(
        f"""
        SELECT {_INPUT_COLUMNS} FROM pending_inputs
        WHERE user_id = $1 AND status = 'waiting' ORDER BY id
        """,
        user_id,
    )
    return [_input(r) for r in rows]


async def unsent_inputs(conn: Connection, user_id: int) -> list[Input]:
    """Questions a run asked whose message is not written yet."""
    rows = await conn.fetch(
        f"""
        SELECT {_INPUT_COLUMNS} FROM pending_inputs
        WHERE user_id = $1 AND status = 'waiting' AND outbound_id IS NULL ORDER BY id
        """,
        user_id,
    )
    return [_input(r) for r in rows]


async def set_input_outbound(conn: Connection, input_id: int, outbound_id: int) -> None:
    await conn.execute(
        "UPDATE pending_inputs SET outbound_id = $2 WHERE id = $1", input_id, outbound_id
    )


async def input_quoted(conn: Connection, user_id: int, wa_message_id: str) -> Input | None:
    """The question whose message the user quoted, if it still waits."""
    row = await conn.fetchrow(
        f"""
        SELECT {", ".join(f"p.{c.strip()}" for c in _INPUT_COLUMNS.split(","))}
        FROM pending_inputs p JOIN outbound_messages o ON o.id = p.outbound_id
        WHERE p.user_id = $1 AND o.wa_message_id = $2 AND p.status = 'waiting'
        """,
        user_id,
        wa_message_id,
    )
    return _input(row) if row else None


async def answer_input(conn: Connection, input_id: int, answer: str) -> bool:
    """Answer a waiting question; False if it no longer waits."""
    result = await conn.execute(
        """
        UPDATE pending_inputs SET status = 'answered', answer = $2, answered_at = now()
        WHERE id = $1 AND status = 'waiting'
        """,
        input_id,
        answer,
    )
    return result == "UPDATE 1"


async def set_input_item(conn: Connection, input_id: int, item_id: UUID) -> None:
    """The vault item that holds the code a question received (Phase 7)."""
    await conn.execute(
        "UPDATE pending_inputs SET vault_item_id = $2 WHERE id = $1", input_id, item_id
    )


async def forget_code(conn: Connection, input_id: int) -> None:
    """A code is kept only until the task has read it: its vault item is deleted."""
    item = await conn.fetchval(
        "SELECT vault_item_id FROM pending_inputs WHERE id = $1 AND kind = 'code'", input_id
    )
    await conn.execute(
        "UPDATE pending_inputs SET answer = NULL, vault_item_id = NULL "
        "WHERE id = $1 AND kind = 'code'",
        input_id,
    )
    if item is not None:
        await conn.execute("DELETE FROM vault_items WHERE id = $1", item)


async def recently_closed_code(conn: Connection, user_id: int, *, minutes: int) -> Input | None:
    """A code question that stopped waiting less than ``minutes`` ago."""
    row = await conn.fetchrow(
        f"""
        SELECT {_INPUT_COLUMNS} FROM pending_inputs
        WHERE user_id = $1 AND kind = 'code' AND status <> 'waiting'
          AND COALESCE(answered_at, expires_at) > now() - make_interval(mins => $2)
        ORDER BY id DESC LIMIT 1
        """,
        user_id,
        minutes,
    )
    return _input(row) if row else None


async def close_inputs(
    conn: Connection, task_id: int, status: Literal["expired", "cancelled"]
) -> int:
    result = await conn.execute(
        "UPDATE pending_inputs SET status = $2, answer = NULL "
        "WHERE task_id = $1 AND status = 'waiting'",
        task_id,
        status,
    )
    return int(result.split()[-1])
