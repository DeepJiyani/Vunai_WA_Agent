"""Changes to a task that several places make: closing it with everything that waits
on it, and the jobs and events that wake it. Each runs inside the caller's transaction.
"""

from datetime import datetime
from typing import Literal

from app.db.pool import Connection
from app.db.repos import approvals, browser, events, jobs, tasks
from app.db.repos.tasks import Status, Task
from app.tasks.states import check_change

WAKE_JOB = "task_wake"  # a follow-up is due
EXPIRE_JOB = "task_expire"  # the task's 7 days are over
APPROVAL_EXPIRE_JOB = "approval_expire"
WAKE_EVENT = "task_wake"
APPROVAL_EVENT = "approval_decided"
INPUT_EVENT = "input_answered"
BROWSER_EVENT = "browser_done"  # a browser job of the task ended (Phase 8)
TASK_EVENTS = frozenset({WAKE_EVENT, APPROVAL_EVENT, INPUT_EVENT, BROWSER_EVENT})


def wake_key(task_id: int) -> str:
    return f"task-wake:{task_id}"


def expire_key(task_id: int) -> str:
    return f"task-expire:{task_id}"


async def move(conn: Connection, task: Task, status: Status) -> None:
    """A legal change to a status that is not an end (raises ``IllegalChange``)."""
    check_change(task.status, status)
    if status != task.status:
        await tasks.set_status(conn, task.id, status)


async def close(
    conn: Connection,
    task: Task,
    status: Literal["done", "failed", "cancelled"],
    *,
    result: str | None = None,
    evidence: list[str] | None = None,
    fail_reason: str | None = None,
) -> None:
    """End a task: its follow-up and expiry jobs, waiting questions, approvals and
    browser runs go."""
    check_change(task.status, status)
    await tasks.finish(
        conn, task.id, status, result=result, evidence=evidence, fail_reason=fail_reason
    )
    await jobs.cancel_pending(conn, wake_key(task.id))
    await jobs.cancel_pending(conn, expire_key(task.id))
    await tasks.close_inputs(conn, task.id, "cancelled" if status == "cancelled" else "expired")
    await approvals.close_for_task(conn, task.id)
    await browser.cancel(conn, user_id=task.user_id, task_id=task.id)


async def schedule_wake(conn: Connection, task: Task, at: datetime, note: str) -> None:
    """The task's follow-up: a later one replaces an earlier one."""
    await jobs.cancel_pending(conn, wake_key(task.id))
    await jobs.schedule(
        conn,
        kind=WAKE_JOB,
        at=at,
        user_id=task.user_id,
        payload={"task_id": task.id},
        dedupe_key=wake_key(task.id),
    )
    await tasks.set_follow_up(conn, task.id, note)


async def schedule_expiry(conn: Connection, task: Task) -> None:
    await jobs.schedule(
        conn,
        kind=EXPIRE_JOB,
        at=task.expires_at,
        user_id=task.user_id,
        payload={"task_id": task.id},
        dedupe_key=expire_key(task.id),
    )


async def wake(
    conn: Connection,
    user_id: int,
    kind: str,
    *,
    task_id: int,
    dedupe_key: str,
    payload: dict[str, object] | None = None,
) -> None:
    """Wake the task in a run of its own (a no-op if this wake was added before)."""
    await events.insert(
        conn,
        user_id=user_id,
        kind=kind,
        payload={"task_id": task_id, **(payload or {})},
        dedupe_key=dedupe_key,
    )
