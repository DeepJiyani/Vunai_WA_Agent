"""The listener connection (D16): wake-ups, reconnecting, one worker per PC."""

import asyncio
import contextlib
import uuid
from collections.abc import AsyncGenerator

import asyncpg
import pytest

from app.db.repos import events
from app.db.repos.events import INBOX_CHANNEL
from app.worker.wakeup import AnotherWorkerRunning, Listener
from tests.db.helpers import active_user


@contextlib.asynccontextmanager
async def listening(dsn: str, host: str, wake: asyncio.Event) -> AsyncGenerator[Listener]:
    listener = Listener(dsn, channel=INBOX_CHANNEL, host=host, wake=wake)
    task = asyncio.create_task(listener.run())
    try:
        await asyncio.wait_for(listener.ready.wait(), 10)
        yield listener
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def host() -> str:
    return f"test-{uuid.uuid4().hex[:8]}"


async def test_a_new_inbox_event_wakes_the_worker(db: asyncpg.Connection, test_dsn: str) -> None:
    user = await active_user(db)
    wake = asyncio.Event()
    async with listening(test_dsn, host(), wake):
        assert wake.is_set()  # set on connect, so the worker polls at once
        wake.clear()
        await events.insert(db, user_id=user.id, kind="message")
        await asyncio.wait_for(wake.wait(), 5)


async def test_a_killed_listener_reconnects_and_wakes_the_worker(
    db: asyncpg.Connection, test_dsn: str
) -> None:
    wake = asyncio.Event()
    async with listening(test_dsn, host(), wake) as listener:
        wake.clear()
        killed = await db.fetch(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE application_name = 'wa_agent_listener' AND datname = current_database()"
        )
        assert len(killed) == 1
        await asyncio.wait_for(wake.wait(), 10)
        assert listener.connects == 2 and listener.ready.is_set()


async def test_restart_opens_a_new_connection(test_dsn: str) -> None:
    wake = asyncio.Event()
    async with listening(test_dsn, host(), wake) as listener:
        wake.clear()
        listener.restart()
        await asyncio.wait_for(wake.wait(), 10)
        assert listener.connects == 2


async def test_only_one_worker_runs_per_pc(test_dsn: str) -> None:
    name = host()
    async with listening(test_dsn, name, asyncio.Event()):
        second = Listener(test_dsn, channel=INBOX_CHANNEL, host=name, wake=asyncio.Event())
        with pytest.raises(AnotherWorkerRunning):
            await asyncio.wait_for(second.run(), 10)
        async with listening(test_dsn, host(), asyncio.Event()):  # another PC is fine
            pass
