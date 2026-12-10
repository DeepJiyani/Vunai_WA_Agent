"""The jobs loop: runs each due job once, with retries.

Rule 3: a job never sends a message. A job that concerns a user puts an event in
that user's inbox, in the same transaction that marks the job done, and the chat
worker acts on it under the user's lock.
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Mapping

import asyncpg

from app.core import crash_points
from app.core.logging import get_logger
from app.db.pool import DATABASE_ERRORS, Connection
from app.db.repos import jobs
from app.db.repos.jobs import Job

logger = get_logger("scheduler.jobs")

# What a handler wants written in the transaction that marks its job done.
Finish = Callable[[Connection], Awaitable[None]]
# A handler does the job's work with its own short transactions. It can run more
# than once (a crash, a retry), so what it does must be safe to repeat.
Handler = Callable[[asyncpg.Pool, Job], Awaitable[Finish | None]]

POLL_SECONDS = 5.0
LOCK_SECONDS = 120
HANDLER_TIMEOUT_S = 60.0
RETRY_BASE_SECONDS = 30.0  # then 2, 8 and 32 minutes
ERROR_CHARS = 300


def retry_wait(attempt: int) -> float:
    return RETRY_BASE_SECONDS * 4 ** (attempt - 1)


class JobsLoop:
    def __init__(
        self,
        pool: asyncpg.Pool,
        handlers: Mapping[str, Handler],
        *,
        owner: str,
        poll_seconds: float = POLL_SECONDS,
        handler_timeout: float = HANDLER_TIMEOUT_S,
    ) -> None:
        self._pool = pool
        self._handlers = dict(handlers)
        self._owner = owner
        self._poll_seconds = poll_seconds
        self._handler_timeout = handler_timeout

    async def run(self, stop: asyncio.Event) -> None:
        """Run due jobs until ``stop`` is set."""
        while not stop.is_set():
            try:
                await self.run_due()
            except DATABASE_ERRORS as exc:
                logger.error("Cannot look for jobs (%s)", type(exc).__name__)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=self._poll_seconds)

    async def run_due(self) -> int:
        """Run every job that is due now; returns how many were started."""
        started = 0
        while True:
            async with self._pool.acquire() as conn:
                job = await jobs.claim_due(conn, owner=self._owner, lock_seconds=LOCK_SECONDS)
            if job is None:
                return started
            started += 1
            await self._run(job)

    async def _run(self, job: Job) -> None:
        try:
            handler = self._handlers.get(job.kind)
            if handler is None:
                raise LookupError(f"no handler for job kind '{job.kind}'")
            async with asyncio.timeout(self._handler_timeout):
                finish = await handler(self._pool, job)
            async with self._pool.acquire() as conn, conn.transaction():
                if not await jobs.complete(conn, job.id, self._owner):
                    logger.warning(
                        "Job %s (%s) was taken over; its result is dropped", job.id, job.kind
                    )
                    return
                if finish:
                    await finish(conn)
        except Exception as exc:
            await self._failed(job, exc)
        else:
            logger.info("Job %s (%s) done", job.id, job.kind)
            crash_points.reached("after_job")

    async def _failed(self, job: Job, exc: Exception) -> None:
        error = f"{type(exc).__name__}: {exc}"[:ERROR_CHARS]
        async with self._pool.acquire() as conn:
            status = await jobs.retry_or_fail(
                conn, job, self._owner, error=error, retry_in_seconds=retry_wait(job.attempts)
            )
        level = logger.error if status == "failed" else logger.warning
        level(
            "Job %s (%s) attempt %s failed (%s); now %s",
            job.id,
            job.kind,
            job.attempts,
            type(exc).__name__,
            status,
        )
