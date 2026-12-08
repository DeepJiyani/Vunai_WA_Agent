"""The jobs loop against Postgres (D14): run once, retries, dedupe keys, job to inbox."""

import asyncio

import asyncpg

from app.db.pool import Connection
from app.db.repos import events, jobs
from app.db.repos.jobs import Job
from app.integrations.fake_client import FakeClient
from app.scheduler.handlers import HOUSEKEEPING, handlers, schedule_housekeeping
from app.scheduler.jobs_loop import Finish, JobsLoop
from tests.db.helpers import active_user, row, value
from tests.support.chat import fake_embedder


async def count(db: asyncpg.Connection, sql: str, *args: object) -> int:
    return await value(db, f"SELECT count(*) FROM {sql}", *args)


async def test_a_due_job_runs_once_when_two_loops_race(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    runs: list[int] = []

    async def handler(pool: asyncpg.Pool, job: Job) -> None:
        runs.append(job.id)
        await asyncio.sleep(0.1)

    for _ in range(3):
        await jobs.schedule(db, kind="test")
    await jobs.schedule(db, kind="test", in_seconds=3600)  # not due yet
    loops = [JobsLoop(worker_pool, {"test": handler}, owner=f"loop:{n}") for n in (1, 2)]

    started = await asyncio.gather(*(loop.run_due() for loop in loops))

    assert sum(started) == 3 and sorted(runs) == sorted(set(runs)) and len(runs) == 3
    assert await count(db, "jobs WHERE status = 'done'") == 3
    assert await count(db, "jobs WHERE status = 'pending'") == 1


async def test_a_failing_job_is_retried_later_and_fails_for_good_in_the_end(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    async def handler(pool: asyncpg.Pool, job: Job) -> None:
        raise RuntimeError("cannot do it")

    job_id = await jobs.schedule(db, kind="test", max_attempts=2)
    loop = JobsLoop(worker_pool, {"test": handler}, owner="loop:1")

    assert await loop.run_due() == 1
    job = await row(db, "SELECT *, due_at - now() AS wait FROM jobs WHERE id = $1", job_id)
    assert (job["status"], job["attempts"]) == ("pending", 1)
    assert job["last_error"] == "RuntimeError: cannot do it"
    assert 25 <= job["wait"].total_seconds() <= 30  # backoff: not run again at once
    assert await loop.run_due() == 0

    await db.execute("UPDATE jobs SET due_at = now()")
    assert await loop.run_due() == 1
    job = await row(db, "SELECT * FROM jobs WHERE id = $1", job_id)
    assert (job["status"], job["attempts"]) == ("failed", 2) and job["finished_at"] is not None


async def test_a_job_whose_worker_died_is_picked_up_again(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    done: list[int] = []

    async def handler(pool: asyncpg.Pool, job: Job) -> None:
        done.append(job.attempts)

    await jobs.schedule(db, kind="test")
    dead = await jobs.claim_due(db, owner="dead:1", lock_seconds=120)
    assert dead is not None
    loop = JobsLoop(worker_pool, {"test": handler}, owner="loop:1")
    assert await loop.run_due() == 0  # still locked by the dead worker

    await db.execute("UPDATE jobs SET locked_until = now() - interval '1 second'")
    assert await loop.run_due() == 1 and done == [2]
    assert not await jobs.complete(db, dead.id, "dead:1")  # the old owner cannot finish it


async def test_a_job_kind_nobody_handles_fails_without_stopping_the_loop(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    await jobs.schedule(db, kind="from_the_future", max_attempts=1)
    assert await JobsLoop(worker_pool, {}, owner="loop:1").run_due() == 1
    assert await value(db, "SELECT status FROM jobs") == "failed"


async def test_a_dedupe_key_is_free_again_once_its_job_is_done(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    async def handler(pool: asyncpg.Pool, job: Job) -> None:
        return None

    assert await jobs.schedule(db, kind="test", dedupe_key="close:1") is not None
    assert await jobs.schedule(db, kind="test", dedupe_key="close:1") is None
    await JobsLoop(worker_pool, {"test": handler}, owner="loop:1").run_due()
    assert await jobs.schedule(db, kind="test", dedupe_key="close:1") is not None


async def test_a_job_reaches_its_user_through_the_inbox_in_the_same_transaction(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db)

    async def handler(pool: asyncpg.Pool, job: Job) -> Finish:
        async def add_event(conn: Connection) -> None:
            assert job.user_id is not None
            await events.insert(conn, user_id=job.user_id, kind="job_done", payload=job.payload)
            if (job.payload or {}).get("fail"):
                raise RuntimeError("after the event was added")

        return add_event

    await jobs.schedule(db, kind="test", user_id=user.id, payload={"fail": True}, max_attempts=1)
    loop = JobsLoop(worker_pool, {"test": handler}, owner="loop:1")
    await loop.run_due()
    assert await count(db, "events") == 0  # rolled back together with "done"
    assert await value(db, "SELECT status FROM jobs") == "failed"

    await jobs.schedule(db, kind="test", user_id=user.id, payload={"note": "hi"})
    await loop.run_due()
    event = await row(db, "SELECT user_id, kind, payload FROM events")
    assert tuple(event) == (user.id, "job_done", {"note": "hi"})


async def test_housekeeping_tidies_model_calls_and_schedules_tomorrow(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    await db.execute(
        """
        INSERT INTO llm_calls (purpose, model, status, started_at) VALUES
            ('chat', 'm', 'reserved', now() - interval '11 minutes'),
            ('chat', 'm', 'reserved', now() - interval '1 minute'),
            ('chat', 'm', 'ok', now() - interval '31 days')
        """
    )
    await schedule_housekeeping(db)
    await schedule_housekeeping(db)  # a second worker start adds nothing
    assert await count(db, "jobs") == 1

    model = FakeClient()
    every_handler = handlers(fake_embedder(worker_pool, model), retention_days=90)
    assert await JobsLoop(worker_pool, every_handler, owner="loop:1").run_due() == 1
    assert model.embed_calls == []  # no fact is without its vector

    statuses = await db.fetch("SELECT status FROM llm_calls ORDER BY started_at")
    assert [r["status"] for r in statuses] == ["abandoned", "reserved"]
    upcoming = await row(
        db, "SELECT kind, due_at - now() AS wait FROM jobs WHERE status = 'pending'"
    )
    assert (
        upcoming["kind"] == HOUSEKEEPING and 23.9 <= upcoming["wait"].total_seconds() / 3600 <= 24
    )
