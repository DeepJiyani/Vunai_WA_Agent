"""Waking the worker: LISTEN on its own connection, and noticing the PC slept.

The worker also polls every second, so a missed notification only costs a moment.
The listener connection has a second job: it holds a session advisory lock that
allows one worker process per PC, which is what makes it safe to free a dead
worker's locks at start-up.
"""

import asyncio
import contextlib
import time
from collections.abc import Callable

import asyncpg

from app.core.logging import get_logger

logger = get_logger("worker.wakeup")

WORKER_LOCK_NAMESPACE = 7302  # pg_advisory_lock(namespace, hashtext(host/schema))
CONNECT_TIMEOUT_S = 10
WATCHDOG_INTERVAL_S = 15.0
WATCHDOG_TIMEOUT_S = 5.0
MAX_BACKOFF_S = 30.0
CLOCK_JUMP_S = 30.0

_CONNECTION_ERRORS = (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError)


class AnotherWorkerRunning(Exception):
    """A worker process on this PC already holds the worker lock."""

    def __init__(self, host: str) -> None:
        super().__init__(f"Another worker is already running on {host}. Stop it first.")


class Listener:
    """Sets ``wake`` when the inbox channel is notified, and after every (re)connect."""

    def __init__(
        self,
        dsn: str,
        *,
        channel: str,
        host: str,
        wake: asyncio.Event,
        watchdog_interval: float = WATCHDOG_INTERVAL_S,
    ) -> None:
        self._dsn = dsn
        self._channel = channel
        self._host = host
        self._wake = wake
        self._watchdog_interval = watchdog_interval
        self._reconnect = asyncio.Event()
        self.ready = asyncio.Event()  # set while connected, listening and holding the lock
        self.connects = 0

    def restart(self) -> None:
        """Drop the connection and open a new one (after the PC woke from sleep)."""
        self._reconnect.set()

    async def run(self) -> None:
        """Listen until cancelled, reconnecting with a growing wait.

        Raises:
            AnotherWorkerRunning: another process holds this PC's worker lock.
        """
        backoff = 1.0
        while True:
            try:
                conn = await asyncpg.connect(
                    self._dsn,
                    timeout=CONNECT_TIMEOUT_S,
                    server_settings={"application_name": "wa_agent_listener"},
                )
            except _CONNECTION_ERRORS as exc:
                logger.warning(
                    "Listener cannot connect (%s); next try in %.0f s", type(exc).__name__, backoff
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, MAX_BACKOFF_S)
                continue
            try:
                await self._listen(conn)
                backoff = 1.0
            except _CONNECTION_ERRORS as exc:
                logger.warning("Listener connection lost (%s); reconnecting", type(exc).__name__)
            finally:
                self.ready.clear()
                conn.terminate()

    async def _listen(self, conn: asyncpg.Connection) -> None:
        """Hold the worker lock and listen until the connection dies or a restart is asked."""
        # One worker per PC and schema: an advisory lock covers the whole database, and
        # a worker of another schema (the reminder soak, a test) shares no table with
        # this one. The real database has one schema, so there it is one per PC.
        got_lock = await conn.fetchval(
            "SELECT pg_try_advisory_lock($1, hashtext($2 || '/' || current_schema()))",
            WORKER_LOCK_NAMESPACE,
            self._host,
        )
        if not got_lock:
            raise AnotherWorkerRunning(self._host)
        self._reconnect.clear()
        conn.add_termination_listener(lambda _: self._reconnect.set())
        await conn.add_listener(self._channel, lambda *_: self._wake.set())
        self.connects += 1
        self.ready.set()
        self._wake.set()  # look for work at once: notifications were missed while away
        logger.info("Listening for new messages")

        while not self._reconnect.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._reconnect.wait(), timeout=self._watchdog_interval)
                return
            await asyncio.wait_for(conn.fetchval("SELECT 1"), timeout=WATCHDOG_TIMEOUT_S)


class ClockWatch:
    """Notices that the wall clock jumped ahead between two looks: the PC was asleep."""

    def __init__(self, max_gap: float = CLOCK_JUMP_S, clock: Callable[[], float] = time.time):
        self._max_gap = max_gap
        self._clock = clock
        self._last = clock()

    def jumped(self) -> float | None:
        """Seconds since the last look, if that is longer than a running loop explains."""
        now = self._clock()
        gap, self._last = now - self._last, now
        return gap if gap > self._max_gap else None
