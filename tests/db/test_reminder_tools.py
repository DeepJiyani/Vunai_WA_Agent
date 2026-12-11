"""The reminder tools against Postgres (D1, D6)."""

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import asyncpg
import pytest
from pydantic import ValidationError

from app.agent.registry import NoArgs, Registry, ToolContext, ToolOutput, ToolRefused
from app.agent.tools import reminders as reminder_tools
from app.agent.tools.reminders import (
    CancelArgs,
    CancelReminder,
    ListReminders,
    SetArgs,
    SetReminder,
    SnoozeArgs,
    SnoozeReminder,
    UpdateArgs,
    UpdateReminder,
)
from app.db.repos import reminders
from app.integrations.fake_client import FakeClient, fake_tool_turn
from app.reminders.firing import job_key
from app.worker import model_call
from app.worker.turn import run_turn
from tests.db.helpers import active_user, take_lock, value
from tests.support.chat import incoming, turn_deps
from tests.support.fakes import FakeSender

TZ = "Asia/Kolkata"
PHONE, OTHER = "919800000007", "919800000008"


def now() -> datetime:
    return datetime.now(ZoneInfo(TZ)).replace(second=0, microsecond=0)


def at(delta: timedelta) -> str:
    return f"{now() + delta:%Y-%m-%d %H:%M}"


def ctx(pool: asyncpg.Pool, user_id: int) -> ToolContext:
    return ToolContext(
        pool=pool, user_id=user_id, session_id=None, key=uuid4(), now=now(), timezone=TZ
    )


async def apply(
    db: asyncpg.Connection, pool: asyncpg.Pool, user_id: int, tool: Any, args: Any
) -> tuple[ToolContext, ToolOutput]:
    context = ctx(pool, user_id)
    async with db.transaction():
        return context, await tool.apply(db, context, args)


async def set_one(
    db: asyncpg.Connection, pool: asyncpg.Pool, user_id: int, **fields: Any
) -> ToolOutput:
    values = {"text": "Call the doctor", "at": at(timedelta(days=1)), "heard": "at 9 am", **fields}
    return (await apply(db, pool, user_id, SetReminder(), SetArgs(**values)))[1]


async def pending_keys(db: asyncpg.Connection) -> list[str]:
    rows = await db.fetch("SELECT dedupe_key FROM jobs WHERE status = 'pending' ORDER BY id")
    return [r["dedupe_key"] for r in rows]


async def test_set_stores_the_reminder_and_its_first_job_together(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    context, out = await apply(
        db,
        worker_pool,
        user.id,
        SetReminder(),
        SetArgs(text=" Call   the doctor ", at=at(timedelta(days=1)), heard="9 am", repeat="daily"),
    )
    reminder = await reminders.get(db, out.payload["id"])
    assert reminder is not None and reminder.text == "Call the doctor"
    assert reminder.repeat.kind == "daily" and reminder.next_at is not None
    assert await value(db, "SELECT tool_key FROM reminders") == context.key
    assert await pending_keys(db) == [job_key(reminder.id, reminder.next_at)]
    assert out.payload["repeat"].startswith("every day at ")
    assert out.report is not None and out.report.action == "reminder_set"
    assert out.checkable[1] == out.payload["next"]  # the reply may quote the day and time
    assert (
        SetReminder().redact(SetArgs(text="Call the doctor", at="2026-12-11 08:00", heard="8 am"))[
            "chars"
        ]
        == 15
    )


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"at": "kal savare"}, "invalid_time"),
        ({"at": "2020-01-01 08:00"}, "in_the_past"),
        ({"repeat": "every_n_minutes", "every": 10}, "too_often"),
        ({"repeat": "every_n_days"}, "invalid_repeat"),
    ],
)
async def test_set_refuses_what_cannot_be_kept(
    db: asyncpg.Connection,
    worker_pool: asyncpg.Pool,
    fields: dict,
    code: str,  # type: ignore[type-arg]
) -> None:
    user = await active_user(db, PHONE)
    with pytest.raises(ToolRefused) as refused:
        await set_one(db, worker_pool, user.id, **fields)
    assert refused.value.code == code
    assert await value(db, "SELECT count(*) FROM reminders") == 0
    assert await pending_keys(db) == []


async def test_set_refuses_more_than_the_limit(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reminder_tools, "MAX_REMINDERS_PER_USER", 1)
    user = await active_user(db, PHONE)
    await set_one(db, worker_pool, user.id)
    with pytest.raises(ToolRefused) as refused:
        await set_one(db, worker_pool, user.id, text="Second")
    assert refused.value.code == "too_many"


def test_a_text_that_is_too_long_is_refused_by_its_arguments() -> None:
    with pytest.raises(ValidationError):
        Registry.parse(
            SetReminder(), {"text": "x" * 201, "at": "2026-12-11 08:00", "heard": "8 am"}
        )


async def test_list_shows_this_users_reminders_with_stopped_ones(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user, other = await active_user(db, PHONE), await active_user(db, OTHER)
    mine = await set_one(db, worker_pool, user.id, text="Mine")
    stopped = await set_one(db, worker_pool, user.id, text="Stopped one", repeat="daily")
    await set_one(db, worker_pool, other.id, text="Theirs")
    await reminders.stop(db, stopped.payload["id"], "no_answer")

    listed = await ListReminders().run(ctx(worker_pool, user.id), NoArgs())
    shown = [(r["text"], r["status"]) for r in listed.payload["reminders"]]
    assert sorted(shown) == [("Mine", "active"), ("Stopped one", "stopped")]
    assert mine.payload["next"] in listed.checkable


async def test_update_moves_the_job_and_restarts_a_stopped_one(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    out = await set_one(db, worker_pool, user.id, repeat="daily")
    reminder_id = out.payload["id"]
    old = await reminders.get(db, reminder_id)
    assert old is not None and old.next_at is not None

    _, moved = await apply(
        db,
        worker_pool,
        user.id,
        UpdateReminder(),
        UpdateArgs(id=reminder_id, at=at(timedelta(days=2))),
    )
    new = await reminders.get(db, reminder_id)
    assert new is not None and new.next_at is not None and new.next_at > old.next_at
    assert await pending_keys(db) == [job_key(reminder_id, new.next_at)]  # the old job is gone
    assert moved.payload["changed"] is True

    await reminders.stop(db, reminder_id, "no")
    await apply(db, worker_pool, user.id, UpdateReminder(), UpdateArgs(id=reminder_id))
    restarted = await reminders.get(db, reminder_id)
    assert restarted is not None and restarted.status == "active" and restarted.stopped_at is None


async def test_cancel_removes_the_job_and_cannot_touch_another_users(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user, other = await active_user(db, PHONE), await active_user(db, OTHER)
    mine = await set_one(db, worker_pool, user.id)
    theirs = await set_one(db, worker_pool, other.id, text="Theirs")
    with pytest.raises(ToolRefused) as refused:
        await apply(
            db, worker_pool, user.id, CancelReminder(), CancelArgs(ids=[theirs.payload["id"]])
        )
    assert refused.value.code == "not_found"

    _, out = await apply(
        db, worker_pool, user.id, CancelReminder(), CancelArgs(ids=[mine.payload["id"]])
    )
    assert out.payload["cancelled"] == [{"id": mine.payload["id"], "text": "Call the doctor"}]
    assert out.report is not None and out.report.action == "reminder_cancelled"
    assert len(await pending_keys(db)) == 1  # only the other user's job is left


async def test_snooze_adds_one_occurrence(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    out = await set_one(db, worker_pool, user.id, repeat="daily")
    _, snoozed = await apply(
        db, worker_pool, user.id, SnoozeReminder(), SnoozeArgs(id=out.payload["id"], minutes=60)
    )
    assert snoozed.payload["snoozed"] is True
    keys = await pending_keys(db)
    assert len(keys) == 2 and any(":snooze:" in key for key in keys)


async def test_a_time_said_in_the_message_before_counts_as_heard(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    """11 December 2026: "search the weather and remind me at 8 AM" is answered with a
    request to confirm; "yes, set that reminder" then has no time of its own."""
    user = await active_user(db, PHONE)
    args = SetArgs(text="Carry an umbrella", at=at(timedelta(days=1)), heard="8 AM")
    alone = replace(ctx(worker_pool, user.id), user_text="Yes, set that reminder")
    with pytest.raises(ToolRefused) as refused:
        async with db.transaction():
            await SetReminder().apply(db, alone, args)
    assert refused.value.code in ("time_not_heard", "hour_missing")
    after = replace(alone, earlier_text="Check the weather and remind me at 8 AM tomorrow")
    async with db.transaction():
        out = await SetReminder().apply(db, after, args)
    assert out.report is not None and out.report.action == "reminder_set"


async def test_snooze_moves_a_one_off_that_has_not_fired(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    out = await set_one(db, worker_pool, user.id)
    _, snoozed = await apply(
        db, worker_pool, user.id, SnoozeReminder(), SnoozeArgs(id=out.payload["id"], minutes=60)
    )
    assert snoozed.payload["snoozed"] is True
    assert len(await pending_keys(db)) == 1  # moved, not added
    listed = await reminders.list_for_user(db, user.id)
    assert [r.id for r in listed] == [out.payload["id"]]


async def test_a_turn_where_the_model_sets_a_reminder(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(model_call, "RETRY_BASE_DELAY_S", 0.0)
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "kal savare 8 vage dawai yaad apavje")
    tomorrow = f"{now() + timedelta(days=1):%Y-%m-%d} 08:00"
    model = FakeClient(
        [
            fake_tool_turn(
                (
                    "set_reminder",
                    {"text": "Dawai levani", "at": tomorrow, "heard": "kal savare 8 vage"},
                )
            ),
            "Reminder set!",
        ]
    )
    sender = FakeSender()
    await run_turn(turn_deps(worker_pool, sender, model), await take_lock(db, user.id))

    assert [s.body for s in sender.sent] == ["Reminder set!"]  # backed by the done call
    assert await value(db, "SELECT status FROM tool_calls") == "done"
    assert await value(db, "SELECT text FROM reminders") == "Dawai levani"
    assert len(await pending_keys(db)) == 1
