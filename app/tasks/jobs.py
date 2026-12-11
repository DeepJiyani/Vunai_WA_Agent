"""Job handlers of tasks and approvals. As every job, they never send: a job that
concerns a user adds an event to their inbox, in the transaction that completes it.

- ``task_wake``: a follow-up is due; the task wakes in a run of its own.
- ``task_expire``: the task's 7 days are over; it wakes, and its turn ends it with
  the fixed text (the budget check comes first in ``task_turn``).
- ``approval_expire``: an approval that still waits past its deadline expires. The
  deadline counts from delivery, so a check that comes too early is scheduled again.
"""

from datetime import datetime, timedelta
from typing import cast

import asyncpg

from app.agent import approvals as approval_flow
from app.core.logging import get_logger
from app.db.pool import Connection
from app.db.repos import approvals, tasks
from app.db.repos.jobs import Job
from app.scheduler.jobs_loop import Finish
from app.tasks import ops

logger = get_logger("tasks.jobs")

RUNNING_TOO_LONG = timedelta(hours=1)  # an approved call still "running": its worker died


async def task_wake_job(pool: asyncpg.Pool, job: Job) -> Finish:
    async def finish(conn: Connection) -> None:
        await _wake(conn, job, ops.WAKE_EVENT)

    return finish


async def task_expire_job(pool: asyncpg.Pool, job: Job) -> Finish:
    async def finish(conn: Connection) -> None:
        await _wake(conn, job, ops.WAKE_EVENT)

    return finish


async def _wake(conn: Connection, job: Job, kind: str) -> None:
    task = await tasks.get(conn, int((job.payload or {})["task_id"]), lock=True)
    if task is None or task.finished:
        return
    await ops.wake(
        conn, task.user_id, kind, task_id=task.id, dedupe_key=f"{job.kind}:{task.id}:{job.id}"
    )
    logger.info("Task %s woken by its %s job", task.id, job.kind)


async def approval_expire_job(pool: asyncpg.Pool, job: Job) -> Finish:
    async def finish(conn: Connection) -> None:
        approval = await approvals.get(conn, int((job.payload or {})["approval_id"]), lock=True)
        if approval is None:
            return
        now = cast(datetime, await conn.fetchval("SELECT now()"))
        if approval.status == "running" and now - approval.created_at > RUNNING_TOO_LONG:
            # The worker died while the approved call ran: it may have acted; never again.
            await approvals.decide(conn, approval.id, "failed", result={"error": "unknown"})
            return
        if approval.status != "waiting":
            return
        limit = await approval_flow.deadline(conn, approval)
        if limit is None or now < limit:
            again = limit if limit is not None else now + approval_flow.NO_STATUS_GRACE
            await approval_flow.schedule_expiry(conn, approval, again, attempt=job.id)
            return
        await approvals.decide(conn, approval.id, "expired")
        if approval.task_id is not None:
            await ops.wake(
                conn,
                approval.user_id,
                ops.APPROVAL_EVENT,
                task_id=approval.task_id,
                dedupe_key=f"approval-decided:{approval.id}",
                payload={"approval_id": approval.id, "decision": "expired"},
            )
        logger.info("Approval %s expired", approval.id)

    return finish
