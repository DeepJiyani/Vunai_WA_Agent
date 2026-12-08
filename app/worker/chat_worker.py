"""The chat worker: claims users who have work and runs one turn for each.

Up to ``concurrency`` users are served at once; one user is never in two turns,
because a turn only runs while this process holds the user's lock. The loop is woken
by the listener and also polls every second.
"""

import asyncio
import contextlib
import os
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import asyncpg

from app.core.logging import get_logger
from app.db.pool import DATABASE_ERRORS
from app.db.repos import conversations
from app.db.repos.conversations import Claim, LockLost
from app.worker.lock import RENEWALS_PER_LEASE, keep_locks
from app.worker.session_work import CLOSE_QUIET_SECONDS
from app.worker.wakeup import ClockWatch

logger = get_logger("worker.chat")

MAX_ERROR_WAIT_S = 15.0

# One turn for a claimed user; returns the seconds to leave the user alone afterwards.
RunTurn = Callable[[Claim], Awaitable[float]]


@dataclass(frozen=True)
class WorkerConfig:
    host: str  # one worker process runs per host; lock owners are "host:pid:random"
    concurrency: int
    lease_seconds: int
    quiet_seconds: float
    max_wait_seconds: float
    close_quiet_seconds: float = CLOSE_QUIET_SECONDS  # before a due session is closed
    poll_seconds: float = 1.0
    failure_cooldown_seconds: float = 5.0  # after a turn that failed, before the next try


@dataclass
class _Turn:
    claim: Claim
    task: asyncio.Task[None]


class ChatWorker:
    def __init__(
        self,
        pool: asyncpg.Pool,
        config: WorkerConfig,
        run_turn: RunTurn,
        wake: asyncio.Event,
        *,
        on_resume: Callable[[], None] | None = None,
        clock_watch: ClockWatch | None = None,
    ) -> None:
        self._pool = pool
        self._config = config
        self._run_turn = run_turn
        self._wake = wake
        self._on_resume = on_resume
        self._clock_watch = clock_watch or ClockWatch()
        self._owner = f"{config.host}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
        self._turns: dict[int, _Turn] = {}

    @property
    def busy(self) -> int:
        """How many turns are running."""
        return len(self._turns)

    async def run(self, stop: asyncio.Event) -> None:
        """Serve users until ``stop`` is set or this task is cancelled.

        The caller must hold this PC's worker lock (the listener takes it): any lock
        owned by this host is then left over from a dead process and is freed here.
        """
        async with self._pool.acquire() as conn:
            freed = await conversations.release_host_locks(conn, self._config.host)
        if freed:
            logger.warning("Freed %s locks left by a worker that died", freed)

        keeper = asyncio.create_task(
            keep_locks(
                self._pool,
                lambda: [t.claim for t in self._turns.values()],
                self._lock_lost,
                interval=self._config.lease_seconds / RENEWALS_PER_LEASE,
            ),
            name="lock-keeper",
        )
        try:
            await self._serve(stop)
        finally:
            await self._stop_turns()
            keeper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await keeper

    async def _serve(self, stop: asyncio.Event) -> None:
        errors = 0
        while not stop.is_set():
            await self._after_sleep()
            self._wake.clear()
            try:
                started = await self._claim_one()
                errors = 0
            except DATABASE_ERRORS as exc:
                errors += 1
                logger.error("Cannot look for work (%s)", type(exc).__name__)
                await self._pool.expire_connections()  # the next try gets fresh ones
                await _wait(stop, min(2.0**errors, MAX_ERROR_WAIT_S))
                continue
            if not started:
                await _wait_any(stop, self._wake, timeout=self._config.poll_seconds)

    async def _claim_one(self) -> bool:
        """Claim one user and start their turn; False if every slot is busy or none has work."""
        if len(self._turns) >= self._config.concurrency:
            return False
        async with self._pool.acquire() as conn:
            claim = await conversations.claim_next(
                conn,
                owner=self._owner,
                lease_seconds=self._config.lease_seconds,
                quiet_seconds=self._config.quiet_seconds,
                max_wait_seconds=self._config.max_wait_seconds,
                close_quiet_seconds=self._config.close_quiet_seconds,
            )
        if claim is None:
            return False
        stale = self._turns.get(claim.user_id)
        if stale:  # our own lease ran out and we claimed the user again
            stale.task.cancel()
        task = asyncio.create_task(self._turn(claim), name=f"turn-user-{claim.user_id}")
        self._turns[claim.user_id] = _Turn(claim, task)
        return True

    async def _turn(self, claim: Claim) -> None:
        cooldown = self._config.failure_cooldown_seconds
        try:
            cooldown = await self._run_turn(claim)
        except LockLost:
            logger.warning("Turn for user %s stopped: another worker took over", claim.user_id)
        except asyncio.CancelledError:
            cooldown = 0  # stopping, or the lock is gone: nothing to wait for
            raise
        except Exception:
            logger.exception("Turn for user %s failed", claim.user_id)
        finally:
            current = self._turns.get(claim.user_id)
            if current and current.claim == claim:
                del self._turns[claim.user_id]
            await asyncio.shield(self._release(claim, cooldown))
            self._wake.set()  # a slot is free, and this user may have more work

    async def _release(self, claim: Claim, cooldown: float) -> None:
        """Give the lock back. If that fails, the lease simply runs out."""
        try:
            async with self._pool.acquire() as conn:
                await conversations.release(conn, claim, retry_in_seconds=cooldown)
        except DATABASE_ERRORS as exc:
            logger.warning(
                "Could not release user %s (%s); the lease will run out",
                claim.user_id,
                type(exc).__name__,
            )

    def _lock_lost(self, claim: Claim) -> None:
        turn = self._turns.get(claim.user_id)
        if turn and turn.claim == claim:
            logger.warning("Lock on user %s lost: stopping the turn", claim.user_id)
            turn.task.cancel()

    async def _after_sleep(self) -> None:
        """If the PC slept, its connections are dead: start with fresh ones."""
        gap = self._clock_watch.jumped()
        if gap is None:
            return
        logger.warning("The clock jumped %.0f s (the PC slept?): reconnecting", gap)
        await self._pool.expire_connections()
        if self._on_resume:
            self._on_resume()

    async def _stop_turns(self) -> None:
        """Cancel running turns. A send in flight still records its outcome first."""
        tasks = [turn.task for turn in self._turns.values()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


async def _wait(stop: asyncio.Event, seconds: float) -> None:
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(stop.wait(), timeout=seconds)


async def _wait_any(stop: asyncio.Event, wake: asyncio.Event, *, timeout: float) -> None:
    """Return when either event is set, or after ``timeout`` seconds."""
    waiters = [asyncio.ensure_future(stop.wait()), asyncio.ensure_future(wake.wait())]
    try:
        await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for waiter in waiters:
            waiter.cancel()
