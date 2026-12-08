"""Job handlers. Phase 1 has one: daily housekeeping."""

import asyncpg

from app.core.logging import get_logger
from app.db.pool import Connection
from app.db.repos import jobs, llm_calls
from app.db.repos.jobs import Job
from app.scheduler.jobs_loop import Finish, Handler

logger = get_logger("scheduler.handlers")

HOUSEKEEPING = "housekeeping"
DAY_SECONDS = 24 * 60 * 60
ABANDONED_AFTER_MINUTES = 10  # a model call still "reserved" after this died with its process
KEEP_LLM_CALLS_DAYS = 30


async def schedule_housekeeping(conn: Connection, *, in_seconds: float = 0) -> None:
    """Make sure one housekeeping job is waiting (a no-op if there is one already)."""
    await jobs.schedule(conn, kind=HOUSEKEEPING, in_seconds=in_seconds, dedupe_key=HOUSEKEEPING)


async def housekeeping(pool: asyncpg.Pool, job: Job) -> Finish:
    """Tidy the model-call records, then schedule tomorrow's run."""
    async with pool.acquire() as conn:
        abandoned = await llm_calls.mark_abandoned(conn, older_than_minutes=ABANDONED_AFTER_MINUTES)
        deleted = await llm_calls.delete_older_than(conn, days=KEEP_LLM_CALLS_DAYS)
    logger.info(
        "Housekeeping: %s model calls marked abandoned, %s old records deleted",
        abandoned,
        deleted,
    )

    async def schedule_next(conn: Connection) -> None:
        await schedule_housekeeping(conn, in_seconds=DAY_SECONDS)

    return schedule_next


HANDLERS: dict[str, Handler] = {HOUSEKEEPING: housekeeping}
