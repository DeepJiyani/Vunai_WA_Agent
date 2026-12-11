"""Reminders in the worker's turn, against Postgres (D3 notice, D4, D5)."""

from datetime import timedelta

import asyncpg
import pytest

from app.db.repos import reminders
from app.db.repos.reminders import Reminder
from app.integrations.fake_client import FakeClient
from app.reminders.firing import FiringRules, fire
from app.reminders.schedule import Repeat, to_local
from app.worker import model_call
from app.worker.turn import run_turn
from tests.db.helpers import active_user, take_lock, value
from tests.support.chat import incoming, turn_deps
from tests.support.fakes import FakeSender

PHONE = "919800000006"
TZ = "Asia/Kolkata"


@pytest.fixture(autouse=True)
def no_wait_between_model_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(model_call, "RETRY_BASE_DELAY_S", 0.0)


class Rig:
    def __init__(self, db: asyncpg.Connection, pool: asyncpg.Pool, *answers: str) -> None:
        self.db, self.pool = db, pool
        self.sender = FakeSender()
        self.model = FakeClient(answers)

    async def turn(self, user_id: int) -> None:
        claim = await take_lock(self.db, user_id)
        await run_turn(turn_deps(self.pool, self.sender, self.model), claim)

    async def due(
        self,
        user_id: int,
        ago: timedelta = timedelta(seconds=5),
        text: str = "Take the medicine",
        repeat: Repeat = Repeat("daily"),
    ) -> Reminder:
        """A reminder whose occurrence has just fired."""
        now = await value(self.db, "SELECT now()")
        due = (now - ago).replace(microsecond=0)
        reminder = await reminders.add(
            self.db, user_id=user_id, text=text, timezone=TZ,
            first_local=to_local(due, TZ), repeat=repeat, next_at=due,
        )  # fmt: skip
        payload = {"reminder_id": reminder.id, "due_at": due.isoformat(), "snoozed": False}
        async with self.pool.acquire() as conn, conn.transaction():
            await fire(conn, payload, FiringRules())
        return reminder

    async def occurrence_id(self) -> int:
        return await value(self.db, "SELECT max(id) FROM reminder_occurrences")


async def test_a_due_reminder_goes_with_buttons_inside_the_window(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    await rig.due(user.id)
    await rig.turn(user.id)

    [sent] = rig.sender.sent
    occurrence = await rig.occurrence_id()
    assert sent.body == "Reminder: Take the medicine"
    assert [b.id for b in sent.buttons] == [
        f"rem:{occurrence}:done",
        f"rem:{occurrence}:s10",
        f"rem:{occurrence}:s60",
    ]
    assert rig.model.calls == []  # no model call
    history = await db.fetch("SELECT role, text FROM messages WHERE user_id = $1", user.id)
    assert [(r["role"], r["text"]) for r in history] == [
        ("assistant", "Reminder: Take the medicine")
    ]
    assert await value(db, "SELECT count(*) FROM events WHERE processed_at IS NULL") == 0


async def test_outside_the_window_it_goes_as_the_template(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await db.execute("UPDATE conversations SET last_user_message_at = now() - interval '2 days'")
    rig = Rig(db, worker_pool)
    await rig.due(user.id, text="Dawai\nlevani")
    await rig.turn(user.id)
    [sent] = rig.sender.sent
    assert sent.template is not None and sent.template.name == "reminder_v1"
    assert sent.template.params == ("Dawai levani",)
    assert await value(db, "SELECT kind FROM outbound_messages") == "reminder"


async def test_a_late_reminder_says_so(db: asyncpg.Connection, worker_pool: asyncpg.Pool) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    await rig.due(user.id, ago=timedelta(hours=2))
    await rig.turn(user.id)
    assert "Sorry it is late." in rig.sender.sent[0].body


async def test_done_is_marked_once_and_hidden_from_the_model(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    await rig.due(user.id)
    await rig.turn(user.id)
    occurrence = await rig.occurrence_id()
    press = {"reply_id": f"rem:{occurrence}:done", "reply_type": "button_reply"}
    for _ in range(2):  # pressed twice
        await incoming(worker_pool, PHONE, "Done", type="interactive", details=press)
        await rig.turn(user.id)

    assert [s.body for s in rig.sender.sent][1:] == ["Great, marked as done."]  # once
    assert await value(db, "SELECT done_at IS NOT NULL FROM reminder_occurrences") is True
    assert rig.model.calls == []
    assert await value(db, "SELECT count(*) FROM messages WHERE type = 'command'") == 2


async def test_snooze_reopens_a_one_off_for_ten_minutes(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    """Seen on 11 December 2026: the snoozed reminder came, but the list said there were
    none and it could not be cancelled, because the one-off stayed finished."""
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    reminder = await rig.due(user.id, repeat=Repeat("none"))
    await rig.turn(user.id)
    occurrence = await rig.occurrence_id()
    press = {"reply_id": f"rem:{occurrence}:s10", "reply_type": "button_reply"}
    await incoming(worker_pool, PHONE, "Snooze 10 min", type="interactive", details=press)
    await rig.turn(user.id)

    assert rig.sender.sent[-1].body.startswith("Okay, you will be reminded again at ")
    jobs_ = await db.fetch(
        "SELECT due_at FROM jobs WHERE status = 'pending' AND dedupe_key LIKE $1",
        f"reminder:{reminder.id}:%",
    )
    assert len(jobs_) == 1
    now = await value(db, "SELECT now()")
    assert timedelta(minutes=9) < jobs_[0]["due_at"] - now <= timedelta(minutes=10)
    reopened = await reminders.get(db, reminder.id)
    assert reopened is not None and reopened.status == "active"
    assert reopened.next_at == jobs_[0]["due_at"]
    assert [r.id for r in await reminders.list_for_user(db, user.id)] == [reminder.id]
    # Pressing Snooze again moves it: still one pending job.
    await incoming(
        worker_pool,
        PHONE,
        "Snooze 1 hour",
        type="interactive",
        details={"reply_id": f"rem:{occurrence}:s60", "reply_type": "button_reply"},
    )
    await rig.turn(user.id)
    assert (
        await value(
            db,
            "SELECT count(*) FROM jobs WHERE status = 'pending' AND dedupe_key LIKE $1",
            f"reminder:{reminder.id}:%",
        )
        == 1
    )


async def test_snooze_gives_a_repeat_one_extra_occurrence(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    reminder = await rig.due(user.id)
    await rig.turn(user.id)
    occurrence = await rig.occurrence_id()
    press = {"reply_id": f"rem:{occurrence}:s10", "reply_type": "button_reply"}
    await incoming(worker_pool, PHONE, "Snooze 10 min", type="interactive", details=press)
    await rig.turn(user.id)
    snoozes = await db.fetch(
        "SELECT payload FROM jobs WHERE status = 'pending' AND dedupe_key LIKE $1",
        f"reminder:{reminder.id}:snooze:%",
    )
    assert len(snoozes) == 1 and snoozes[0]["payload"]["snoozed"] is True
    assert (
        await value(db, "SELECT count(*) FROM jobs WHERE status = 'pending' AND kind = 'reminder'")
        == 2
    )  # the series goes on


async def test_a_press_on_a_cancelled_reminder_says_it_is_not_active(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    reminder = await rig.due(user.id)
    await rig.turn(user.id)
    occurrence = await rig.occurrence_id()
    await reminders.cancel(db, user.id, [reminder.id])
    press = {"reply_id": f"rem:{occurrence}:s60", "reply_type": "button_reply"}
    await incoming(worker_pool, PHONE, "Snooze 1 hour", type="interactive", details=press)
    await rig.turn(user.id)
    assert rig.sender.sent[-1].body == "This reminder is no longer active."
    assert await value(db, "SELECT count(*) FROM jobs WHERE dedupe_key LIKE '%snooze%'") == 0


async def test_a_press_and_a_typed_message_in_one_turn(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool, "Glad you took it!")
    await rig.due(user.id)
    await rig.turn(user.id)
    occurrence = await rig.occurrence_id()
    press = {"reply_id": f"rem:{occurrence}:done", "reply_type": "button_reply"}
    await incoming(worker_pool, PHONE, "Done", type="interactive", details=press)
    await incoming(worker_pool, PHONE, "aaje dawai lidhi")
    await rig.turn(user.id)

    assert [s.body for s in rig.sender.sent][1:] == ["Great, marked as done.", "Glad you took it!"]
    assert [m.content for m in rig.model.calls[0].messages][-1] == "aaje dawai lidhi"
    assert "Done" not in [m.content for m in rig.model.calls[0].messages]


async def test_missed_reminders_are_told_once_before_the_reply(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool, "Hello!", "Hi again!")
    reminder = await rig.due(user.id, ago=timedelta(hours=8), text="Pay the electricity bill")
    assert await value(db, "SELECT outcome FROM reminder_occurrences") == "missed"
    await rig.turn(user.id)
    assert rig.sender.sent == []  # nothing is sent for a missed occurrence

    await incoming(worker_pool, PHONE, "kem cho")
    await rig.turn(user.id)
    await incoming(worker_pool, PHONE, "su chale?")
    await rig.turn(user.id)
    bodies = [s.body for s in rig.sender.sent]
    assert bodies[0].startswith("The system was off for a while, so these reminders were missed:")
    assert "- Pay the electricity bill (" in bodies[0]
    assert bodies[1:] == ["Hello!", "Hi again!"]  # told once
    assert (
        await value(
            db, "SELECT count(*) FROM jobs WHERE dedupe_key LIKE $1", f"reminder:{reminder.id}:%"
        )
        >= 1
    )
