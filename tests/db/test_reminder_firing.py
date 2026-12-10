"""Firing reminder occurrences against Postgres (D2, D3, D7 for the firing part)."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import cast

import asyncpg

from app.db.repos import reminders
from app.db.repos.reminders import Reminder
from app.memory.embedder import Embedder
from app.reminders.firing import DUE_EVENT, FiringRules, fire, job_key, schedule_occurrence
from app.reminders.schedule import Repeat, to_local
from app.scheduler.handlers import handlers
from app.scheduler.jobs_loop import JobsLoop
from tests.db.helpers import active_user, value

TZ = "Asia/Kolkata"
RULES = FiringRules()


async def make(db: asyncpg.Connection, due_ago: timedelta, repeat: Repeat = Repeat()) -> Reminder:
    """A reminder whose current occurrence was due ``due_ago`` before now."""
    user = await active_user(db)
    now = await value(db, "SELECT now()")
    due = (now - due_ago).replace(microsecond=0)
    reminder = await reminders.add(
        db,
        user_id=user.id,
        text="Take the medicine",
        timezone=TZ,
        first_local=to_local(due, TZ),
        repeat=repeat,
        next_at=due,
    )
    await schedule_occurrence(db, reminder, due)
    return reminder


def payload(reminder: Reminder, *, snoozed: bool = False, due: datetime | None = None) -> dict:  # type: ignore[type-arg]
    due_at = due or reminder.next_at
    assert due_at is not None
    return {"reminder_id": reminder.id, "due_at": due_at.isoformat(), "snoozed": snoozed}


async def run_fire(pool: asyncpg.Pool, data: dict) -> None:  # type: ignore[type-arg]
    async with pool.acquire() as conn, conn.transaction():
        await fire(conn, data, RULES)


async def due_events(db: asyncpg.Connection) -> list[dict]:  # type: ignore[type-arg]
    rows = await db.fetch("SELECT payload FROM events WHERE kind = $1 ORDER BY id", DUE_EVENT)
    return [r["payload"] for r in rows]


async def test_a_one_off_fires_once_and_finishes(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    reminder = await make(db, timedelta(seconds=5))
    await run_fire(worker_pool, payload(reminder))
    await run_fire(worker_pool, payload(reminder))  # the job ran again: nothing more

    occurrences = await db.fetch("SELECT id, outcome FROM reminder_occurrences")
    assert [r["outcome"] for r in occurrences] == ["due"]
    assert await due_events(db) == [{"occurrence_id": occurrences[0]["id"]}]
    after = await reminders.get(db, reminder.id)
    assert after is not None and after.status == "finished" and after.next_at is None


async def test_a_daily_reminder_schedules_tomorrow(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    reminder = await make(db, timedelta(seconds=5), Repeat("daily"))
    assert reminder.next_at is not None
    await run_fire(worker_pool, payload(reminder))

    after = await reminders.get(db, reminder.id)
    tomorrow = reminder.next_at + timedelta(days=1)
    assert after is not None and after.status == "active" and after.next_at == tomorrow
    key = job_key(reminder.id, tomorrow)
    assert await value(db, "SELECT due_at FROM jobs WHERE dedupe_key = $1", key) == tomorrow


async def test_a_cancelled_or_changed_reminder_ignores_its_old_job(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    cancelled = await make(db, timedelta(seconds=5))
    old = payload(cancelled)
    await reminders.cancel(db, cancelled.user_id, [cancelled.id])
    await run_fire(worker_pool, old)

    changed = await reminders.add(
        db,
        user_id=cancelled.user_id,
        text="Water the plants",
        timezone=TZ,
        first_local=datetime(2026, 12, 11, 8, 0),
        repeat=Repeat(),
        next_at=datetime.now(UTC) + timedelta(days=1),
    )
    await run_fire(worker_pool, payload(changed, due=datetime.now(UTC) - timedelta(seconds=5)))
    assert await value(db, "SELECT count(*) FROM reminder_occurrences") == 0
    assert await due_events(db) == []


async def test_two_hours_late_is_sent_as_late(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    reminder = await make(db, timedelta(hours=2))
    await run_fire(worker_pool, payload(reminder))
    assert await value(db, "SELECT outcome FROM reminder_occurrences") == "late"
    assert len(await due_events(db)) == 1


async def test_eight_hours_late_is_missed_and_a_repeat_skips_ahead(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    reminder = await make(db, timedelta(days=3, hours=8), Repeat("daily"))
    await run_fire(worker_pool, payload(reminder))
    assert await value(db, "SELECT outcome FROM reminder_occurrences") == "missed"
    assert await due_events(db) == []  # nothing is sent; the user is told later
    after = await reminders.get(db, reminder.id)
    now = await value(db, "SELECT now()")
    assert after is not None and after.next_at is not None
    assert now < after.next_at <= now + timedelta(days=1)  # the days between are skipped
    assert await value(db, "SELECT count(*) FROM reminder_occurrences") == 1


async def test_a_snooze_fires_also_after_a_one_off_finished(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    reminder = await make(db, timedelta(seconds=5))
    await run_fire(worker_pool, payload(reminder))
    snooze_at = await value(db, "SELECT date_trunc('second', now())")
    await run_fire(worker_pool, payload(reminder, snoozed=True, due=snooze_at))
    rows = await db.fetch("SELECT outcome, snoozed FROM reminder_occurrences ORDER BY id")
    assert [(r["outcome"], r["snoozed"]) for r in rows] == [("due", False), ("due", True)]
    assert len(await due_events(db)) == 2
    after = await reminders.get(db, reminder.id)
    assert after is not None and after.status == "finished"  # the snooze changes no schedule


async def test_two_workers_firing_the_same_occurrence_fire_it_once(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    reminder = await make(db, timedelta(seconds=5), Repeat("daily"))
    data = payload(reminder)
    await asyncio.gather(*(run_fire(worker_pool, data) for _ in range(4)))
    assert await value(db, "SELECT count(*) FROM reminder_occurrences") == 1
    assert len(await due_events(db)) == 1
    pending = await value(db, "SELECT count(*) FROM jobs WHERE status = 'pending'")
    assert pending == 2  # this occurrence's own job (unclaimed here) and tomorrow's


async def test_the_jobs_loop_fires_a_due_reminder(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    reminder = await make(db, timedelta(seconds=5), Repeat("daily"))
    every = handlers(cast(Embedder, None), retention_days=90)
    loops = [JobsLoop(worker_pool, every, owner=f"loop:{n}") for n in (1, 2)]
    ran = await asyncio.gather(*(loop.run_due() for loop in loops))
    assert sum(ran) == 1  # the job is claimed by one loop only
    assert await value(db, "SELECT count(*) FROM reminder_occurrences") == 1
    assert len(await due_events(db)) == 1
    assert (
        await value(
            db,
            "SELECT status FROM jobs WHERE dedupe_key = $1",
            job_key(
                reminder.id,
                reminder.next_at,  # type: ignore[arg-type]
            ),
        )
        == "done"
    )
