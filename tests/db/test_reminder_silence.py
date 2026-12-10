"""The 3-day silence rule for repeating reminders, against Postgres (D9, D10)."""

from datetime import timedelta

import asyncpg
import pytest

from app.db.repos import reminders
from app.db.repos.jobs import Job
from app.db.repos.reminders import Reminder
from app.integrations.fake_client import FakeClient
from app.reminders.firing import FiringRules, answer_job, answer_key, fire
from app.reminders.schedule import Repeat, to_local
from app.worker import model_call
from app.worker.turn import run_turn
from tests.db.helpers import active_user, take_lock, value
from tests.support.chat import incoming, turn_deps
from tests.support.fakes import FakeSender

PHONE = "919800000009"
TZ = "Asia/Kolkata"
CHECK = "reminder_check_v1"
RULES = FiringRules(check_template=CHECK)


@pytest.fixture(autouse=True)
def no_wait_between_model_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(model_call, "RETRY_BASE_DELAY_S", 0.0)


class Rig:
    def __init__(self, db: asyncpg.Connection, pool: asyncpg.Pool) -> None:
        self.db, self.pool = db, pool
        self.sender = FakeSender()
        self.model = FakeClient(["Sure!"] * 5)

    async def silent_for(self, days: float) -> None:
        await self.db.execute(
            "UPDATE conversations SET last_user_message_at = now() - make_interval(secs => $1)",
            days * 86400,
        )

    async def reminder(self, user_id: int, repeat: Repeat = Repeat("daily")) -> Reminder:
        """A reminder made 10 days ago, due 5 seconds ago."""
        now = await value(self.db, "SELECT now()")
        due = (now - timedelta(seconds=5)).replace(microsecond=0)
        made = await reminders.add(
            self.db, user_id=user_id, text="Drink water", timezone=TZ,
            first_local=to_local(due, TZ), repeat=repeat, next_at=due,
        )  # fmt: skip
        await self.db.execute(
            "UPDATE reminders SET created_at = now() - interval '10 days' WHERE id = $1", made.id
        )
        found = await reminders.get(self.db, made.id)
        assert found is not None
        return found

    async def fire(self, reminder: Reminder, rules: FiringRules = RULES) -> None:
        assert reminder.next_at is not None
        payload = {"reminder_id": reminder.id, "due_at": reminder.next_at.isoformat()}
        async with self.pool.acquire() as conn, conn.transaction():
            await fire(conn, payload, rules)

    async def turn(self, user_id: int) -> None:
        await run_turn(
            turn_deps(self.pool, self.sender, self.model), await take_lock(self.db, user_id)
        )

    async def press(self, user_id: int, payload: str) -> None:
        await incoming(self.pool, PHONE, "Yes", type="button", details={"payload": payload})
        await self.turn(user_id)

    async def status(self, reminder_id: int) -> str:
        return await value(self.db, "SELECT status FROM reminders WHERE id = $1", reminder_id)

    async def occurrence(self) -> int:
        return await value(self.db, "SELECT max(id) FROM reminder_occurrences")


async def test_after_three_silent_days_the_reminder_asks_by_template(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    reminder = await rig.reminder(user.id)
    await rig.silent_for(3.5)
    await rig.fire(reminder)

    assert await value(db, "SELECT outcome FROM reminder_occurrences") == "asked"
    assert await rig.status(reminder.id) == "asking"
    occurrence = await rig.occurrence()
    pending = await db.fetch("SELECT kind, dedupe_key FROM jobs WHERE status = 'pending'")
    assert [(j["kind"], j["dedupe_key"]) for j in pending] == [
        ("reminder_answer", answer_key(occurrence))
    ]

    await rig.turn(user.id)
    [sent] = rig.sender.sent
    assert sent.template is not None and sent.template.name == CHECK
    assert sent.template.params == ("Drink water",)
    assert sent.template.quick_replies == (f"chk:{occurrence}:yes", f"chk:{occurrence}:no")


async def test_yes_keeps_the_reminder_going(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    reminder = await rig.reminder(user.id)
    await rig.silent_for(4)
    await rig.fire(reminder)
    await rig.turn(user.id)
    occurrence = await rig.occurrence()
    await rig.press(user.id, f"chk:{occurrence}:yes")

    assert rig.sender.sent[-1].body == "Okay, the reminder continues."
    assert await rig.status(reminder.id) == "active"
    kinds = await db.fetch("SELECT kind FROM jobs WHERE status = 'pending'")
    assert [j["kind"] for j in kinds] == ["reminder"]  # the next one; no answer deadline
    assert rig.model.calls == []


async def test_no_stops_it_and_says_so_once(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    reminder = await rig.reminder(user.id)
    await rig.silent_for(4)
    await rig.fire(reminder)
    await rig.turn(user.id)
    await rig.press(user.id, f"chk:{await rig.occurrence()}:no")

    assert rig.sender.sent[-1].body.startswith("Okay, this reminder is stopped.")
    stopped = await reminders.get(db, reminder.id)
    assert stopped is not None and stopped.status == "stopped" and stopped.stop_reason == "no"
    assert await value(db, "SELECT count(*) FROM jobs WHERE status = 'pending'") == 0
    await incoming(worker_pool, PHONE, "kem cho")
    await rig.turn(user.id)
    assert rig.sender.sent[-1].body == "Sure!"  # no second notice about it


async def test_no_answer_in_twelve_hours_stops_it_and_the_next_message_hears_of_it(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    reminder = await rig.reminder(user.id)
    await rig.silent_for(4)
    await rig.fire(reminder)
    await rig.turn(user.id)
    occurrence = await rig.occurrence()
    job = Job(
        1,
        user.id,
        "reminder_answer",
        {"reminder_id": reminder.id, "occurrence_id": occurrence},
        1,
        5,
    )
    finish = await answer_job(worker_pool, job)
    async with worker_pool.acquire() as conn, conn.transaction():
        await finish(conn)
    stopped = await reminders.get(db, reminder.id)
    assert (
        stopped is not None and stopped.status == "stopped" and stopped.stop_reason == "no_answer"
    )

    await rig.press(user.id, f"chk:{occurrence}:yes")  # too late
    assert rig.sender.sent[-1].body == "This reminder is no longer active."
    assert await rig.status(reminder.id) == "stopped"

    for text in ("kem cho", "su chale?"):
        await incoming(worker_pool, PHONE, text)
        await rig.turn(user.id)
    bodies = [s.body for s in rig.sender.sent]
    notices = [b for b in bodies if b.startswith("These reminders were stopped")]
    assert notices == ["These reminders were stopped because there was no answer. "
                       "Ask any time to start one again:\n- Drink water"]  # fmt: skip


async def test_a_done_press_within_three_days_keeps_it_from_asking(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    reminder = await rig.reminder(user.id)
    await rig.silent_for(2.9)
    await rig.fire(reminder)
    await rig.turn(user.id)
    await rig.press(user.id, f"rem:{await rig.occurrence()}:done")  # a message from the user
    assert await value(db, "SELECT outcome FROM reminder_occurrences ORDER BY id LIMIT 1") == "due"
    assert await rig.status(reminder.id) == "active"


async def test_a_one_off_is_never_asked_about(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    reminder = await rig.reminder(user.id, Repeat())
    await rig.silent_for(10)
    await rig.fire(reminder)
    assert await value(db, "SELECT outcome FROM reminder_occurrences") == "due"
    assert await rig.status(reminder.id) == "finished"


async def test_without_the_approved_template_a_silent_repeat_stops_at_once(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    reminder = await rig.reminder(user.id)
    await rig.silent_for(4)
    await rig.fire(reminder, FiringRules())  # no check template
    assert await rig.status(reminder.id) == "stopped"
    assert await value(db, "SELECT count(*) FROM reminder_occurrences") == 0
    assert await value(db, "SELECT count(*) FROM jobs WHERE status = 'pending'") == 0
