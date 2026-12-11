"""Confirming a new Google sign-in or login in WhatsApp (Phase 7).

The page stores the new item as ``pending`` and, in the same transaction, puts a
``vault_confirm`` event in the user's inbox and schedules its expiry. The worker sends
the question with Yes and No; only Yes makes the item active. No, or no answer within
``CONFIRM_TTL_MINUTES``, removes it (and withdraws a Google sign-in at Google). This stops
one person attaching an account or login to someone else's number.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import asyncpg

from app.db.pool import Connection
from app.db.repos import events, jobs
from app.db.repos.jobs import Job
from app.scheduler.jobs_loop import Finish

CONFIRM_EVENT = "vault_confirm"
EXPIRE_JOB = "vault_confirm_expire"
EXPIRE_EVENT = "vault_expire"


async def ask(conn: Connection, *, user_id: int, item_id: UUID, minutes: int) -> None:
    await events.insert(
        conn,
        user_id=user_id,
        kind=CONFIRM_EVENT,
        payload={"item_id": str(item_id)},
        dedupe_key=f"vault-confirm:{item_id}",
    )
    await jobs.schedule(
        conn,
        kind=EXPIRE_JOB,
        at=datetime.now(UTC) + timedelta(minutes=minutes),
        user_id=user_id,
        payload={"item_id": str(item_id)},
        dedupe_key=f"vault-expire:{item_id}",
    )


async def expire_job(pool: asyncpg.Pool, job: Job) -> Finish:
    """No answer in time: the worker removes the item if it still waits (a job never
    calls Google or sends; the worker does)."""

    async def finish(conn: Connection) -> None:
        if job.user_id is None:
            return
        await events.insert(
            conn,
            user_id=job.user_id,
            kind=EXPIRE_EVENT,
            payload=dict(job.payload or {}),
            dedupe_key=f"vault-expired:{(job.payload or {}).get('item_id')}",
        )

    return finish
