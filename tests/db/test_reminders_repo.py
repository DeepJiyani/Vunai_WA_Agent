"""The reminder tables and the jobs additions of Phase 4, against Postgres."""

from datetime import UTC, datetime, timedelta

import asyncpg

from app.db.repos import jobs, reminders
from app.reminders.schedule import Repeat
from tests.db.helpers import active_user, value

FIRST = datetime(2026, 12, 11, 8, 0)


async def add(db: asyncpg.Connection, user_id: int, text: str = "Call the doctor", **fields):  # noqa: ANN201, ANN003
    values = {
        "user_id": user_id,
        "text": text,
        "timezone": "Asia/Kolkata",
        "first_local": FIRST,
        "repeat": Repeat(),
        "next_at": datetime.now(UTC) + timedelta(days=1),
        **fields,
    }
    return await reminders.add(db, **values)


async def test_a_reminder_keeps_its_rule(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    weekly = Repeat("weekly", None, (1, 4))
    saved = await add(db, user.id, repeat=weekly)
    found = await reminders.get(db, saved.id, user_id=user.id)
    assert found == saved
    assert found is not None and found.repeat == weekly and found.status == "active"


async def test_another_users_reminder_is_out_of_reach(db: asyncpg.Connection) -> None:
    user, other = await active_user(db, "919800000001"), await active_user(db, "919800000002")
    theirs = await add(db, other.id)
    assert await reminders.get(db, theirs.id, user_id=user.id) is None
    assert await reminders.cancel(db, user.id, [theirs.id]) == []
    assert await reminders.list_for_user(db, user.id) == []


async def test_an_occurrence_fires_once(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    reminder = await add(db, user.id)
    due = datetime(2026, 12, 11, 2, 30, tzinfo=UTC)
    first = await reminders.add_occurrence(
        db, reminder_id=reminder.id, user_id=user.id, due_at=due, outcome="due"
    )
    again = await reminders.add_occurrence(
        db, reminder_id=reminder.id, user_id=user.id, due_at=due, outcome="late"
    )
    assert first is not None and again is None
    assert await reminders.mark_done(db, first.id) is True
    assert await reminders.mark_done(db, first.id) is False


async def test_asking_then_stopping_and_telling(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    reminder = await add(db, user.id, repeat=Repeat("daily"))
    await reminders.start_asking(db, reminder.id, datetime.now(UTC) + timedelta(hours=12))
    asking = await reminders.get(db, reminder.id)
    assert asking is not None and asking.status == "asking" and asking.next_at is None
    assert await reminders.stop(db, reminder.id, "no_answer") is True
    assert await reminders.stop(db, reminder.id, "no") is False  # stopped already
    assert [r.id for r in await reminders.untold_stopped(db, user.id)] == [reminder.id]
    await reminders.mark_stop_told(db, [reminder.id])
    assert await reminders.untold_stopped(db, user.id) == []


async def test_a_stopped_reminder_can_be_restarted(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    reminder = await add(db, user.id, repeat=Repeat("daily"))
    await reminders.stop(db, reminder.id, "no")
    later = datetime.now(UTC) + timedelta(hours=3)
    await reminders.reschedule(
        db,
        reminder.id,
        text=reminder.text,
        first_local=FIRST,
        repeat=Repeat("daily"),
        next_at=later,
        status="active",
    )
    restarted = await reminders.get(db, reminder.id)
    assert restarted is not None and restarted.status == "active"
    assert restarted.stopped_at is None and restarted.next_at == later


async def test_missed_occurrences_are_told_once(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    reminder = await add(db, user.id, "Take the medicine")
    due = datetime(2026, 12, 11, 2, 30, tzinfo=UTC)
    missed = await reminders.add_occurrence(
        db, reminder_id=reminder.id, user_id=user.id, due_at=due, outcome="missed"
    )
    assert missed is not None
    untold = await reminders.untold_missed(db, user.id)
    assert [(o.id, text) for o, text in untold] == [(missed.id, "Take the medicine")]
    await reminders.mark_told(db, [missed.id])
    assert await reminders.untold_missed(db, user.id) == []


async def test_housekeeping_keeps_stopped_30_days_and_closed_90(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    stopped_new, stopped_old = await add(db, user.id, "a"), await add(db, user.id, "b")
    cancelled_old, active = await add(db, user.id, "c"), await add(db, user.id, "d")
    for one in (stopped_new, stopped_old):
        await reminders.stop(db, one.id, "no_answer")
    await reminders.cancel(db, user.id, [cancelled_old.id])
    await db.execute(
        "UPDATE reminders SET stopped_at = now() - interval '31 days' WHERE id = $1",
        stopped_old.id,
    )
    await db.execute(
        "UPDATE reminders SET updated_at = now() - interval '91 days' WHERE id = ANY($1::bigint[])",
        [cancelled_old.id, active.id],
    )
    assert await reminders.delete_closed(db, stopped_days=30, closed_days=90) == 2
    left = await db.fetch("SELECT text FROM reminders ORDER BY id")
    assert [r["text"] for r in left] == ["a", "d"]  # the new stop, and the active one


async def test_a_job_at_a_set_time_and_its_cancelling(db: asyncpg.Connection) -> None:
    at = datetime(2026, 12, 11, 2, 30, tzinfo=UTC)
    job_id = await jobs.schedule(db, kind="reminder", at=at, dedupe_key="reminder:1:1")
    assert job_id is not None
    assert await value(db, "SELECT due_at FROM jobs WHERE id = $1", job_id) == at
    assert await jobs.schedule(db, kind="reminder", at=at, dedupe_key="reminder:1:1") is None
    assert await jobs.cancel_pending(db, "reminder:1:1") is True
    assert await jobs.cancel_pending(db, "reminder:1:1") is False
    assert await jobs.schedule(db, kind="reminder", at=at, dedupe_key="reminder:1:1") is not None
