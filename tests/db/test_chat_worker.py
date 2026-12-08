"""The chat worker's loop against Postgres (D3, D5, D12, D16): who is claimed when,
users in parallel, one turn per user at a time, lost locks, restarts and stopping."""

import asyncio
import contextlib
import uuid
from collections.abc import AsyncGenerator

import asyncpg

from app.db.repos import conversations
from app.db.repos.conversations import Claim
from app.integrations.fake_client import FakeClient
from app.worker.chat_worker import ChatWorker, RunTurn, WorkerConfig
from app.worker.turn import run_turn
from app.worker.wakeup import ClockWatch
from tests.db.conftest import connect
from tests.db.helpers import active_user, take_lock, value
from tests.support.chat import incoming, turn_deps, until
from tests.support.fakes import FakeSender, HookedModel

PHONES = ["919800000001", "919800000002", "919800000003", "919800000004"]


def config(**changes: object) -> WorkerConfig:
    values: dict = {
        "host": f"test-{uuid.uuid4().hex[:8]}",
        "concurrency": 4,
        "lease_seconds": 60,
        "quiet_seconds": 2.5,
        "max_wait_seconds": 8.0,
        "poll_seconds": 0.05,
        "failure_cooldown_seconds": 0.3,
    }
    return WorkerConfig(**{**values, **changes})


@contextlib.asynccontextmanager
async def running(*workers: ChatWorker) -> AsyncGenerator[None]:
    stop = asyncio.Event()
    tasks = [asyncio.create_task(worker.run(stop)) for worker in workers]
    try:
        yield
    finally:
        stop.set()
        await asyncio.wait_for(asyncio.gather(*tasks), timeout=10)


class Watched:
    """Wraps a turn function and records which users were in a turn at the same time."""

    def __init__(self, run: RunTurn) -> None:
        self._run = run
        self.active: set[int] = set()
        self.most_at_once = 0
        self.same_user_twice = False
        self.turns = 0

    async def __call__(self, claim: Claim) -> float:
        self.same_user_twice |= claim.user_id in self.active
        self.active.add(claim.user_id)
        self.most_at_once = max(self.most_at_once, len(self.active))
        self.turns += 1
        try:
            return await self._run(claim)
        finally:
            self.active.discard(claim.user_id)


async def claim(db: asyncpg.Connection) -> Claim | None:
    return await conversations.claim_next(
        db,
        owner="test:1",
        lease_seconds=60,
        quiet_seconds=2.5,
        max_wait_seconds=8,
        close_quiet_seconds=120,
    )


async def test_a_user_is_claimed_once_they_have_been_quiet(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONES[0])
    await incoming(worker_pool, PHONES[0], "typing...", waited_seconds=0)
    assert await claim(db) is None  # they may still be typing

    await db.execute("UPDATE events SET created_at = now() - interval '3 seconds'")
    first = await claim(db)
    assert first is not None and first.user_id == user.id
    assert await claim(db) is None  # the lock is taken

    await conversations.release(db, first)
    second = await claim(db)
    assert second is not None and second.token == first.token + 1


async def test_constant_typing_is_cut_off_after_the_maximum_wait(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    async def claim_with_long_waits() -> Claim | None:
        return await conversations.claim_next(
            db,
            owner="test:1",
            lease_seconds=60,
            quiet_seconds=5,
            max_wait_seconds=20,
            close_quiet_seconds=120,
        )

    await active_user(db, PHONES[0])
    for waited in (14, 10, 6, 2):  # a message every 4 seconds: never quiet for 5
        await incoming(worker_pool, PHONES[0], "more", waited_seconds=waited)
    assert await claim_with_long_waits() is None

    await incoming(worker_pool, PHONES[0], "the first one", waited_seconds=21)
    assert await claim_with_long_waits() is not None


async def test_users_are_answered_in_parallel_each_exactly_once(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    for phone in PHONES[:3]:
        await active_user(db, phone)
        await incoming(worker_pool, phone, "hello")
        await incoming(worker_pool, phone, "are you there?")
    sender, model = FakeSender(), FakeClient(delay=0.3)
    deps = turn_deps(worker_pool, sender, model)
    watched = Watched(lambda c: run_turn(deps, c))

    async with running(ChatWorker(worker_pool, config(), watched, asyncio.Event())):
        await until(lambda: _all_handled(db))

    assert sorted(sent.to for sent in sender.sent) == PHONES[:3]
    assert len(model.calls) == 3 and watched.most_at_once >= 2
    assert not watched.same_user_twice


async def test_two_workers_never_serve_the_same_user_at_once(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    for phone in PHONES:
        await active_user(db, phone)
        await incoming(worker_pool, phone, "first")
    sent_second: set[str] = set()

    async def more_messages_arrive() -> None:
        for phone in PHONES:
            if phone not in sent_second:
                sent_second.add(phone)
                await incoming(worker_pool, phone, "second")

    sender, model = FakeSender(), HookedModel(during_call=more_messages_arrive)
    model.delay = 0.1
    deps = turn_deps(worker_pool, sender, model)
    watched = Watched(lambda c: run_turn(deps, c))
    workers = [
        ChatWorker(worker_pool, config(concurrency=2), watched, asyncio.Event()) for _ in range(2)
    ]

    async with running(*workers):
        await until(lambda: _all_handled(db))

    assert not watched.same_user_twice
    assert await value(db, "SELECT count(*) FROM outbound_messages WHERE status = 'sent'") == len(
        sender.sent
    )
    # Every message was answered once: one reply for "first", and one for "second"
    # unless it arrived in time to be answered together with "first".
    for phone in PHONES:
        answers = [sent for sent in sender.sent if sent.to == phone]
        assert 1 <= len(answers) <= 2
    unanswered = await value(db, "SELECT count(*) FROM events WHERE processed_at IS NULL")
    assert unanswered == 0


async def test_a_failed_turn_is_tried_again_after_a_pause(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    await active_user(db, PHONES[0])
    await incoming(worker_pool, PHONES[0], "hello")
    starts: list[float] = []

    async def failing(claim: Claim) -> float:
        starts.append(asyncio.get_running_loop().time())
        if len(starts) < 3:
            raise RuntimeError("bug")
        await worker_pool.execute("UPDATE events SET processed_at = now()")
        return 0

    worker = ChatWorker(worker_pool, config(failure_cooldown_seconds=0.4), failing, asyncio.Event())
    async with running(worker):
        await until(lambda: _all_handled(db))

    assert len(starts) == 3
    assert all(later - earlier >= 0.35 for earlier, later in zip(starts, starts[1:], strict=False))
    lock = await db.fetchrow("SELECT lock_owner, lock_expires_at FROM conversations")
    assert lock is not None and tuple(lock) == (None, None)  # released when done


async def test_a_turn_stops_when_its_lock_is_lost(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONES[0])
    await incoming(worker_pool, PHONES[0], "hello")
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def slow(claim: Claim) -> float:
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return 0

    worker = ChatWorker(worker_pool, config(lease_seconds=1), slow, asyncio.Event())
    async with running(worker):
        await asyncio.wait_for(started.wait(), 5)
        other = await take_lock(db, user.id)  # another worker claims the user
        await asyncio.wait_for(cancelled.wait(), 5)

    # The stopped turn did not give away the other worker's lock.
    assert await conversations.fence(db, other) is not None


async def test_a_restart_frees_this_pcs_old_locks_only(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    ours, theirs = await active_user(db, PHONES[0]), await active_user(db, PHONES[1])
    settings = config()
    await db.execute(
        "UPDATE conversations SET lock_expires_at = now() + interval '60 seconds', "
        "lock_owner = CASE WHEN user_id = $1 THEN $2 ELSE 'other-pc:1:abc' END",
        ours.id,
        f"{settings.host}:999:dead",
    )
    for phone in PHONES[:2]:
        await incoming(worker_pool, phone, "hello")
    sender = FakeSender()
    deps = turn_deps(worker_pool, sender, FakeClient())

    async with running(
        ChatWorker(worker_pool, settings, lambda c: run_turn(deps, c), asyncio.Event())
    ):
        await until(lambda: _sent(sender, 1))
        await asyncio.sleep(0.3)

    assert [sent.to for sent in sender.sent] == [PHONES[0]]  # no 60-second wait for ours
    owner = await value(db, "SELECT lock_owner FROM conversations WHERE user_id = $1", theirs.id)
    assert owner == "other-pc:1:abc"


async def test_stopping_cancels_turns_and_gives_their_locks_back(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    await active_user(db, PHONES[0])
    await incoming(worker_pool, PHONES[0], "hello")
    started = asyncio.Event()

    async def slow(claim: Claim) -> float:
        started.set()
        await asyncio.sleep(30)
        return 0

    worker = ChatWorker(worker_pool, config(), slow, asyncio.Event())
    async with running(worker):
        await asyncio.wait_for(started.wait(), 5)
        assert worker.busy == 1

    assert worker.busy == 0
    lock = await db.fetchrow("SELECT lock_owner, lock_expires_at FROM conversations")
    assert lock is not None and tuple(lock) == (None, None)


async def test_connections_killed_during_a_turn_do_not_cause_a_second_reply(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, test_dsn: str
) -> None:
    killer = await connect(test_dsn)  # its own connection: ``db`` is busy polling
    await active_user(db, PHONES[0])
    await incoming(worker_pool, PHONES[0], "hello")
    killed = False

    async def database_connections_die() -> None:
        nonlocal killed
        if not killed:
            killed = True
            await killer.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE application_name = 'wa_agent_tests' AND datname = current_database()"
            )

    sender, model = FakeSender(), HookedModel(during_call=database_connections_die)
    deps = turn_deps(worker_pool, sender, model)
    worker = ChatWorker(worker_pool, config(), lambda c: run_turn(deps, c), asyncio.Event())

    try:
        async with running(worker):
            await until(lambda: _all_handled(db), timeout=20)
    finally:
        await killer.close()

    assert killed and len(sender.sent) == 1
    assert await value(db, "SELECT count(*) FROM outbound_messages") == 1


async def test_after_the_pc_slept_the_worker_starts_with_fresh_connections(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    times = iter([0.0, 1.0, 400.0])  # the third look is minutes later

    def clock() -> float:
        return next(times, 401.0)

    resumed = asyncio.Event()
    worker = ChatWorker(
        worker_pool,
        config(),
        lambda c: asyncio.sleep(0, 0.0),
        asyncio.Event(),
        on_resume=resumed.set,
        clock_watch=ClockWatch(max_gap=30, clock=clock),
    )
    async with running(worker):
        await asyncio.wait_for(resumed.wait(), 5)
        assert await worker_pool.fetchval("SELECT 1") == 1  # the pool still works


async def _all_handled(db: asyncpg.Connection) -> bool:
    open_events = await value(db, "SELECT count(*) FROM events WHERE processed_at IS NULL")
    locked = await value(db, "SELECT count(*) FROM conversations WHERE lock_owner IS NOT NULL")
    return open_events == 0 and locked == 0


async def _sent(sender: FakeSender, at_least: int) -> bool:
    return len(sender.sent) >= at_least


async def test_ctrl_c_gives_the_locks_back_too(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    """On Windows Ctrl+C cancels the worker's task; there is no stop signal."""
    await active_user(db, PHONES[0])
    await incoming(worker_pool, PHONES[0], "hello")
    started = asyncio.Event()

    async def slow(claim: Claim) -> float:
        started.set()
        await asyncio.sleep(30)
        return 0

    worker = ChatWorker(worker_pool, config(), slow, asyncio.Event())
    task = asyncio.create_task(worker.run(asyncio.Event()))
    await asyncio.wait_for(started.wait(), 5)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.wait_for(task, 10)

    lock = await db.fetchrow("SELECT lock_owner, lock_expires_at FROM conversations")
    assert lock is not None and tuple(lock) == (None, None)
    assert await value(db, "SELECT count(*) FROM events WHERE processed_at IS NULL") == 1
