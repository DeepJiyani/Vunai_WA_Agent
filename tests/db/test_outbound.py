"""The send protocol against Postgres (D6 to D9): fenced sending, outcomes, the 24-hour
window, sends in doubt, and what happens when the lock is lost or the task cancelled."""

import asyncio
from datetime import timedelta

import asyncpg
import pytest

from app.db.repos import heartbeats, outbound
from app.db.repos.conversations import Claim, LockLost
from app.integrations.whatsapp_client import Doubtful, NotSent, Rejected
from app.messaging.content import Button, Content, Template
from app.messaging.outbound import Outbox
from tests.db.helpers import active_user, row, take_lock, value
from tests.support.fakes import FakeSender, SentText

PHONE = "919800000001"


async def setup(db: asyncpg.Connection, body: str = "Majama") -> tuple[Claim, int]:
    user = await active_user(db, PHONE)
    claim = await take_lock(db, user.id)
    draft = await outbound.create_draft(db, user_id=user.id, kind="reply", body=body)
    return claim, draft


def outbox(pool: asyncpg.Pool, sender: FakeSender, claim: Claim, phone: str | None = PHONE):
    return Outbox(pool, sender, claim, phone, doubt_grace_seconds=120)


async def status_of(db: asyncpg.Connection, outbound_id: int) -> str:
    return await value(db, "SELECT status FROM outbound_messages WHERE id = $1", outbound_id)


async def api_is_up(db: asyncpg.Connection, started_ago: timedelta) -> None:
    started = await value(db, "SELECT now() - $1::interval", started_ago)
    await heartbeats.beat(db, "api", started)


async def make_check_due(db: asyncpg.Connection, outbound_id: int) -> None:
    await db.execute(
        "UPDATE outbound_messages SET check_after = now() - interval '1 second' WHERE id = $1",
        outbound_id,
    )


async def test_a_draft_is_sent_once_with_our_reference(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    claim, draft = await setup(db)
    sender = FakeSender()

    assert await outbox(worker_pool, sender, claim).send(draft) == "sent"
    assert await outbox(worker_pool, sender, claim).send_due() is True  # nothing left to do

    sent = await row(db, "SELECT * FROM outbound_messages WHERE id = $1", draft)
    assert sent["status"] == "sent" and sent["wa_message_id"] == "wamid.FAKE1"
    assert sent["send_attempt"] == 1 and sent["check_after"] is None
    assert sender.sent == [SentText(PHONE, "Majama", f"ob:{draft}:1:{sent['nonce']}")]


async def test_a_worker_that_lost_the_lock_cannot_send(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    stale, draft = await setup(db)
    current = await take_lock(db, stale.user_id)
    sender = FakeSender()

    with pytest.raises(LockLost):
        await outbox(worker_pool, sender, stale).send(draft)
    assert sender.sent == [] and await status_of(db, draft) == "draft"

    assert await outbox(worker_pool, sender, current).send_due() is True
    assert len(sender.sent) == 1 and await status_of(db, draft) == "sent"


async def test_the_outcome_is_recorded_even_if_the_lock_is_lost_during_the_send(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    claim, draft = await setup(db)

    async def lose_lock(_: SentText) -> None:
        await take_lock(db, claim.user_id)

    assert await outbox(worker_pool, FakeSender(during_send=lose_lock), claim).send(draft) == "sent"
    assert await status_of(db, draft) == "sent"


async def test_a_cancelled_task_still_records_a_send_in_flight(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    claim, draft = await setup(db)
    in_flight, finish = asyncio.Event(), asyncio.Event()

    async def slow(_: SentText) -> None:
        in_flight.set()
        await finish.wait()

    task = asyncio.create_task(outbox(worker_pool, FakeSender(during_send=slow), claim).send(draft))
    await in_flight.wait()
    task.cancel()
    await asyncio.sleep(0)
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await status_of(db, draft) == "sent"


async def test_a_status_that_arrives_before_we_record_the_send_wins(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    claim, draft = await setup(db)
    nonce = await value(db, "SELECT nonce FROM outbound_messages WHERE id = $1", draft)

    async def delivered_already(_: SentText) -> None:
        await outbound.apply_status(
            db, wa_message_id="wamid.FAKE1", status="delivered", ref=(draft, 1, nonce),
            error_code=None, error=None,
        )  # fmt: skip

    sender = FakeSender(during_send=delivered_already)
    await outbox(worker_pool, sender, claim).send(draft)
    sent = await row(db, "SELECT status, wa_message_id FROM outbound_messages WHERE id = $1", draft)
    assert (sent["status"], sent["wa_message_id"]) == ("delivered", "wamid.FAKE1")


async def test_outside_the_window_the_reply_is_held_until_the_user_writes(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    claim, held = await setup(db, "old reply")
    await db.execute(
        "UPDATE conversations SET last_user_message_at = now() - interval '23 hours 56 minutes'"
    )
    sender = FakeSender()
    box = outbox(worker_pool, sender, claim)
    assert await box.send(held) == "held" and sender.sent == []

    # The user writes again: the held reply goes out first, then the new one.
    await db.execute("UPDATE conversations SET last_user_message_at = now()")
    new = await outbound.create_draft(db, user_id=claim.user_id, kind="reply", body="new reply")
    assert await box.release_held() == 1
    assert await box.send_due() is True
    assert [m.body for m in sender.sent] == ["old reply", "new reply"]
    assert await status_of(db, held) == "sent" and await status_of(db, new) == "sent"


REMINDER = Content(
    buttons=(Button("rem:1:done", "Done"), Button("rem:1:s10", "Snooze 10 min")),
    template=Template("reminder_v1", "en", ("Call the doctor",)),
)


async def reminder_draft(db: asyncpg.Connection, content: Content = REMINDER) -> tuple[Claim, int]:
    user = await active_user(db, PHONE)
    claim = await take_lock(db, user.id)
    draft = await outbound.create_draft(
        db, user_id=user.id, kind="reminder", body="Reminder: Call the doctor", content=content
    )
    return claim, draft


async def test_inside_the_window_a_message_with_buttons_goes_with_them(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    claim, draft = await reminder_draft(db)
    sender = FakeSender()
    assert await outbox(worker_pool, sender, claim).send(draft) == "sent"
    [sent] = sender.sent
    assert sent.body == "Reminder: Call the doctor" and sent.buttons == REMINDER.buttons
    assert sent.template is None


async def test_outside_the_window_a_message_with_a_template_goes_as_the_template(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    claim, draft = await reminder_draft(db)
    await db.execute("UPDATE conversations SET last_user_message_at = now() - interval '2 days'")
    sender = FakeSender()
    assert await outbox(worker_pool, sender, claim).send(draft) == "sent"
    [sent] = sender.sent
    assert sent.template == REMINDER.template and sent.buttons == ()
    assert await status_of(db, draft) == "sent"


async def test_outside_the_window_buttons_alone_are_held(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    claim, draft = await reminder_draft(db, Content(buttons=REMINDER.buttons))
    await db.execute("UPDATE conversations SET last_user_message_at = now() - interval '2 days'")
    sender = FakeSender()
    assert await outbox(worker_pool, sender, claim).send(draft) == "held"
    assert sender.sent == []


async def test_meta_saying_the_window_is_closed_holds_the_reply(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    claim, draft = await setup(db)
    sender = FakeSender([Rejected(131047, {"code": 131047})])
    assert await outbox(worker_pool, sender, claim).send(draft) == "held"


async def test_another_refusal_fails_the_reply(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    claim, draft = await setup(db)
    sender = FakeSender([Rejected(131026, {"code": 131026})])
    assert await outbox(worker_pool, sender, claim).send(draft) == "failed"
    error = await value(db, "SELECT error FROM outbound_messages WHERE id = $1", draft)
    assert error == {"code": 131026}


async def test_not_sent_backs_off_and_fails_after_five_attempts(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    claim, draft = await setup(db)
    sender = FakeSender([NotSent("could not connect")] * 5)
    box = outbox(worker_pool, sender, claim)

    assert await box.send_due() is False  # stays a draft, to be tried later
    assert await box.send_due() is True and len(sender.sent) == 1  # not due yet: no new call
    wait = await value(
        db,
        "SELECT extract(epoch FROM next_attempt_at - now()) FROM outbound_messages WHERE id = $1",
        draft,
    )
    assert 3 < wait <= 5

    for _ in range(4):
        await db.execute("UPDATE outbound_messages SET next_attempt_at = now()")
        await box.send_due()
    assert len(sender.sent) == 5 and await status_of(db, draft) == "failed"


async def test_a_send_in_doubt_is_retried_exactly_once(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    claim, draft = await setup(db)
    await api_is_up(db, started_ago=timedelta(hours=1))
    sender = FakeSender([Doubtful("no answer"), Doubtful("no answer")])
    box = outbox(worker_pool, sender, claim)

    assert await box.send(draft) == "sending"
    assert await box.send_due() is True and len(sender.sent) == 1  # within the grace period

    await make_check_due(db, draft)
    await box.send_due()  # no status came while the API was up: one more attempt
    assert len(sender.sent) == 2 and sender.sent[1].ref != sender.sent[0].ref

    await make_check_due(db, draft)
    await box.send_due()  # in doubt again: give up, never a third send
    assert len(sender.sent) == 2 and await status_of(db, draft) == "unknown"


async def test_a_status_update_settles_a_send_in_doubt(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    claim, draft = await setup(db)
    await api_is_up(db, started_ago=timedelta(hours=1))
    sender = FakeSender([Doubtful("no answer")])
    box = outbox(worker_pool, sender, claim)
    await box.send(draft)
    nonce = await value(db, "SELECT nonce FROM outbound_messages WHERE id = $1", draft)
    await outbound.apply_status(
        db, wa_message_id="wamid.LATE", status="sent", ref=(draft, 1, nonce),
        error_code=None, error=None,
    )  # fmt: skip

    await box.send_due()
    assert len(sender.sent) == 1 and await status_of(db, draft) == "sent"


async def test_no_retry_while_the_api_could_have_missed_the_status(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    claim, draft = await setup(db)
    sender = FakeSender([Doubtful("no answer")])
    box = outbox(worker_pool, sender, claim)
    await box.send(draft)
    await make_check_due(db, draft)
    await api_is_up(db, started_ago=timedelta(seconds=0))  # restarted after the send

    await box.send_due()
    assert len(sender.sent) == 1 and await status_of(db, draft) == "sending"
    minutes = await value(
        db,
        "SELECT extract(epoch FROM check_after - now()) / 60 FROM outbound_messages WHERE id = $1",
        draft,
    )
    assert 14 < minutes <= 15


async def test_a_user_without_a_phone_cannot_be_sent_to(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    claim, draft = await setup(db)
    sender = FakeSender()
    assert await outbox(worker_pool, sender, claim, phone=None).send(draft) == "failed"
    assert sender.sent == []
