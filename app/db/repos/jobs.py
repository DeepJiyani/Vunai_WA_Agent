"""The ``jobs`` table: work to do at a set time (housekeeping, reminder occurrences).

A job is claimed with a lock that runs out, so a job whose worker died is picked up
again. ``dedupe_key`` is unique only among open jobs: the same key can be scheduled
again once the earlier job is done.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.db.pool import Connection

_COLUMNS = "id, user_id, kind, payload, attempts, max_attempts"


@dataclass(frozen=True)
class Job:
    id: int
    user_id: int | None
    kind: str
    payload: dict[str, Any] | None
    attempts: int  # including the run that is starting
    max_attempts: int


async def schedule(
    conn: Connection,
    *,
    kind: str,
    in_seconds: float = 0,
    at: datetime | None = None,
    user_id: int | None = None,
    payload: dict[str, Any] | None = None,
    dedupe_key: str | None = None,
    max_attempts: int = 5,
) -> int | None:
    """Add a job due at ``at``, or ``in_seconds`` from now; None if an open job has the
    same key."""
    return await conn.fetchval(
        """
        INSERT INTO jobs (kind, due_at, user_id, payload, dedupe_key, max_attempts)
        VALUES ($1, COALESCE($7, now() + make_interval(secs => $2)), $3, $4, $5, $6)
        ON CONFLICT (dedupe_key) WHERE status IN ('pending', 'running') DO NOTHING
        RETURNING id
        """,
        kind,
        in_seconds,
        user_id,
        payload,
        dedupe_key,
        max_attempts,
        at,
    )


async def cancel_pending(conn: Connection, dedupe_key: str) -> bool:
    """Drop a job that has not started; False if there is none. A running job is left
    alone: its handler checks again whether it still has work to do."""
    result = await conn.execute(
        "DELETE FROM jobs WHERE dedupe_key = $1 AND status = 'pending'", dedupe_key
    )
    return result == "DELETE 1"


async def claim_due(conn: Connection, *, owner: str, lock_seconds: int) -> Job | None:
    """Claim the job that has been due longest; None if nothing is due.

    A running job whose lock ran out counts as due: its worker died. One that died
    on its last attempt is closed as failed instead.
    """
    await conn.execute(
        """
        UPDATE jobs
        SET status = 'failed', finished_at = now(), locked_by = NULL, locked_until = NULL,
            last_error = COALESCE(last_error, 'the worker died while running it')
        WHERE status = 'running' AND locked_until <= now() AND attempts >= max_attempts
        """
    )
    row = await conn.fetchrow(
        f"""
        WITH pick AS (
            SELECT id FROM jobs
            WHERE (status = 'pending' AND due_at <= now())
               OR (status = 'running' AND locked_until <= now())
            ORDER BY due_at
            LIMIT 1
            FOR UPDATE SKIP LOCKED
        )
        UPDATE jobs j
        SET status = 'running', attempts = j.attempts + 1, locked_by = $1,
            locked_until = now() + make_interval(secs => $2)
        FROM pick
        WHERE j.id = pick.id
        RETURNING {", ".join(f"j.{column.strip()}" for column in _COLUMNS.split(","))}
        """,
        owner,
        lock_seconds,
    )
    return Job(**dict(row)) if row else None


async def complete(conn: Connection, job_id: int, owner: str) -> bool:
    """Mark our running job done; False if it is no longer ours."""
    result = await conn.execute(
        """
        UPDATE jobs
        SET status = 'done', finished_at = now(), locked_by = NULL, locked_until = NULL
        WHERE id = $1 AND status = 'running' AND locked_by = $2
        """,
        job_id,
        owner,
    )
    return result == "UPDATE 1"


async def retry_or_fail(
    conn: Connection, job: Job, owner: str, *, error: str, retry_in_seconds: float
) -> str:
    """After a failed run: back to pending for a later try, or failed for good.

    Returns the new status ("gone" if the job is no longer ours).
    """
    status = await conn.fetchval(
        """
        UPDATE jobs
        SET status = CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'pending' END,
            due_at = CASE WHEN attempts >= max_attempts THEN due_at
                          ELSE now() + make_interval(secs => $4) END,
            finished_at = CASE WHEN attempts >= max_attempts THEN now() END,
            last_error = $3, locked_by = NULL, locked_until = NULL
        WHERE id = $1 AND status = 'running' AND locked_by = $2
        RETURNING status
        """,
        job.id,
        owner,
        error,
        retry_in_seconds,
    )
    return status or "gone"
