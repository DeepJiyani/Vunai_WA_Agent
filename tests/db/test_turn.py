"""One turn against Postgres, with a fake model and a fake WhatsApp (D2, D4, D10 to D12)."""

from datetime import UTC, datetime, timedelta

import asyncpg
import pytest

from app.core.exceptions import GeminiIntegrationError
from app.db.repos import conversations, users
from app.db.repos.conversations import LockLost
from app.integrations.base import ChatMessage
from app.integrations.fake_client import FAKE_MODEL, FakeClient, fake_result
from app.integrations.llm_limiter import DailyLimitReached
from app.integrations.whatsapp_client import NotSent, Rejected
from app.messaging.fallbacks import TEXTS
from app.messaging.outbound import queue_admin_text
from app.worker import model_call
from app.worker.turn import run_turn
from tests.db.helpers import active_user, row, take_lock, value
from tests.support.chat import incoming, turn_deps
from tests.support.fakes import FakeSender, HookedModel

PHONE = "919800000001"


@pytest.fixture(autouse=True)
def no_wait_between_model_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(model_call, "RETRY_BASE_DELAY_S", 0.0)


async def turn(
    db: asyncpg.Connection, pool: asyncpg.Pool, user_id: int, sender: FakeSender, model: FakeClient
) -> float:
    claim = await take_lock(db, user_id)
    return await run_turn(turn_deps(pool, sender, model), claim)


async def count(db: asyncpg.Connection, sql: str, *args: object) -> int:
    return await value(db, f"SELECT count(*) FROM {sql}", *args)


def bodies(sender: FakeSender) -> list[str]:
    return [sent.body for sent in sender.sent]


async def test_a_burst_gets_one_model_call_and_one_reply(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    last = ""
    for text in ("kem cho", "aaje su karyu", "jamya ke nahi"):
        last = await incoming(worker_pool, PHONE, text)
    sender, model = FakeSender(), FakeClient(["Majama chhu!"])

    assert await turn(db, worker_pool, user.id, sender, model) == 0

    assert len(model.calls) == 1
    assert model.calls[0].messages == [ChatMessage("user", "kem cho\naaje su karyu\njamya ke nahi")]
    assert model.calls[0].options.model == FAKE_MODEL
    assert bodies(sender) == ["Majama chhu!"]
    assert sender.read == [(last, True)]  # read mark and typing, on the newest message only
    assert await count(db, "events WHERE processed_at IS NULL") == 0
    reply = await row(
        db,
        "SELECT m.role, m.text, o.status, o.kind FROM outbound_messages o "
        "JOIN messages m ON m.id = o.message_id",
    )
    assert tuple(reply) == ("assistant", "Majama chhu!", "sent", "reply")
    assert await count(db, "llm_calls WHERE user_id = $1 AND status = 'ok'", user.id) == 1


async def test_a_message_that_arrives_during_the_model_call_gets_its_own_turn(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "first")

    async def meanwhile() -> None:
        await incoming(worker_pool, PHONE, "second")

    sender, model = FakeSender(), HookedModel(["Reply one", "Reply two"], during_call=meanwhile)
    await turn(db, worker_pool, user.id, sender, model)
    assert bodies(sender) == ["Reply one"]
    assert await count(db, "events WHERE processed_at IS NULL") == 1  # "second" was not lost

    model.during_call = None
    await turn(db, worker_pool, user.id, sender, model)
    assert bodies(sender) == ["Reply one", "Reply two"]
    assert [(m.role, m.content) for m in model.calls[1].messages] == [
        ("user", "first"),
        ("assistant", "Reply one"),
        ("user", "second"),
    ]
    assert await count(db, "events WHERE processed_at IS NULL") == 0


async def test_media_alone_gets_the_text_only_message_without_a_model_call(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    photo = await incoming(worker_pool, PHONE, None, type="image")
    sender, model = FakeSender(), FakeClient()

    await turn(db, worker_pool, user.id, sender, model)

    assert model.calls == [] and await count(db, "llm_calls") == 0
    assert bodies(sender) == [TEXTS["text_only"]["en"]]
    assert sender.read == [(photo, False)]
    assert await value(db, "SELECT kind FROM outbound_messages") == "fallback"
    assert await count(db, "messages WHERE role = 'assistant'") == 0  # not part of the history

    await incoming(worker_pool, PHONE, "aa photo juo")
    await turn(db, worker_pool, user.id, sender, model)
    assert model.calls[0].messages == [ChatMessage("user", "[photo]\naa photo juo")]


async def test_a_reaction_alone_gets_no_reply(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "👍", type="reaction")
    sender, model = FakeSender(), FakeClient()

    await turn(db, worker_pool, user.id, sender, model)

    assert model.calls == [] and sender.sent == [] and sender.read == []
    assert await count(db, "events WHERE processed_at IS NULL") == 0
    assert await count(db, "outbound_messages") == 0


async def test_three_unusable_answers_end_in_the_fallback_in_the_users_script(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "તમે કેમ છો? આજે શું કર્યું?")
    sender, model = FakeSender(), FakeClient([fake_result("")] * 3 + ["never used"])

    await turn(db, worker_pool, user.id, sender, model)

    assert len(model.calls) == 3
    assert bodies(sender) == [TEXTS["model_failure"]["gu"]]
    assert await count(db, "llm_calls WHERE error_code = 'empty'") == 3
    assert await count(db, "events WHERE processed_at IS NULL") == 0


def busy() -> GeminiIntegrationError:
    return GeminiIntegrationError("The model is overloaded.", status_code=503)


async def test_an_overloaded_model_is_asked_again_after_30_and_90_seconds(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "kem cho, aaje su karyu?")
    sender = FakeSender()
    model = FakeClient([busy(), busy(), busy(), busy(), "Majama chhu!"])

    assert await turn(db, worker_pool, user.id, sender, model) == 30  # three tries, then wait
    assert len(model.calls) == 3
    assert await turn(db, worker_pool, user.id, sender, model) == 90  # one try, then wait
    assert len(model.calls) == 4
    assert sender.sent == []
    assert await count(db, "events WHERE processed_at IS NULL") == 1  # still open
    assert await count(db, "outbound_messages") == 0

    assert await turn(db, worker_pool, user.id, sender, model) == 0
    assert len(model.calls) == 5
    assert bodies(sender) == ["Majama chhu!"]
    assert await count(db, "events WHERE processed_at IS NULL") == 0


async def test_five_failed_tries_end_in_one_fallback(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "hello, are you there?")
    sender, model = FakeSender(), FakeClient([busy()] * 5 + ["never used"])

    waits = [await turn(db, worker_pool, user.id, sender, model) for _ in range(3)]

    assert waits == [30, 90, 0]
    assert len(model.calls) == 5
    assert bodies(sender) == [TEXTS["model_failure"]["en"]]
    assert await count(db, "events WHERE processed_at IS NULL") == 0


async def test_a_message_sent_during_the_wait_is_answered_in_the_same_reply(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "first")
    sender, model = FakeSender(), FakeClient([busy(), busy(), busy(), "Both answered"])

    assert await turn(db, worker_pool, user.id, sender, model) == 30
    await incoming(worker_pool, PHONE, "second")
    assert await turn(db, worker_pool, user.id, sender, model) == 0

    assert model.calls[-1].messages == [ChatMessage("user", "first\nsecond")]
    assert bodies(sender) == ["Both answered"]
    assert await count(db, "events WHERE processed_at IS NULL") == 0


async def test_a_network_error_waits_like_an_overload(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "hello, are you there?")
    timeout = GeminiIntegrationError("Network error", status_code=504)
    sender, model = FakeSender(), FakeClient([timeout] * 3)

    assert await turn(db, worker_pool, user.id, sender, model) == 30
    assert sender.sent == []


async def test_the_daily_limit_message_gives_the_reset_time_in_india(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "hello there, how are you?")
    resets_at = datetime(2026, 12, 9, 8, 0, tzinfo=UTC)  # midnight Pacific
    sender, model = FakeSender(), FakeClient([DailyLimitReached(FAKE_MODEL, resets_at)])

    await turn(db, worker_pool, user.id, sender, model)

    assert len(model.calls) == 1  # not retried
    assert bodies(sender) == [TEXTS["daily_limit"]["en"].format(time="1:30 PM")]


async def test_messages_that_keep_failing_stop_using_the_model(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "this one breaks things")
    sender, model = FakeSender(), FakeClient([RuntimeError("bug")] * 3)

    for attempt in (1, 2, 3):
        with pytest.raises(RuntimeError):
            await turn(db, worker_pool, user.id, sender, model)
        assert await value(db, "SELECT attempts FROM events") == attempt
    assert sender.sent == []

    await turn(db, worker_pool, user.id, sender, model)  # the fourth turn gives up
    assert len(model.calls) == 3
    assert bodies(sender) == [TEXTS["model_failure"]["en"]]
    event = await row(db, "SELECT processed_at, last_error FROM events")
    assert event["processed_at"] is not None and "gave up" in event["last_error"]


async def test_a_user_blocked_after_their_message_was_saved_gets_nothing(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "hello")
    await users.set_status(db, phone=PHONE, status="blocked")
    sender, model = FakeSender(), FakeClient()

    await turn(db, worker_pool, user.id, sender, model)

    assert model.calls == [] and sender.sent == [] and sender.read == []
    assert await count(db, "events WHERE processed_at IS NULL") == 0
    assert await count(db, "outbound_messages") == 0 and await count(db, "llm_calls") == 0


async def test_only_invited_numbers_reach_the_worker(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    await incoming(worker_pool, "919811111111", "hello?", expect="ignored")
    assert await count(db, "messages") == 0 and await count(db, "events") == 0

    invited = await users.invite(db, phone=PHONE)
    await incoming(worker_pool, PHONE, "kem cho")
    claim = await conversations.claim_next(
        db,
        owner="test:1",
        lease_seconds=60,
        quiet_seconds=2.5,
        max_wait_seconds=8,
        close_quiet_seconds=120,
    )
    assert claim is not None and claim.user_id == invited.id  # the only user with work
    sender, model = FakeSender(), FakeClient(["Majama"])
    await run_turn(turn_deps(worker_pool, sender, model), claim)

    assert bodies(sender) == ["Majama"]
    assert await value(db, "SELECT status FROM users WHERE id = $1", invited.id) == "active"
    assert await count(db, "llm_calls") == 1


async def test_a_held_reply_goes_out_before_the_new_one_when_the_user_writes_again(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "first")
    await db.execute("UPDATE conversations SET last_user_message_at = now() - interval '25 hours'")
    sender, model = FakeSender(), FakeClient(["Reply one", "Reply two"])
    await turn(db, worker_pool, user.id, sender, model)
    assert sender.sent == [] and await value(db, "SELECT status FROM outbound_messages") == "held"

    await incoming(worker_pool, PHONE, "second")
    await turn(db, worker_pool, user.id, sender, model)
    assert bodies(sender) == ["Reply one", "Reply two"]
    assert [m.content for m in model.calls[1].messages] == ["first", "Reply one", "second"]


async def test_new_messages_wait_behind_a_reply_that_could_not_be_sent(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "first")
    sender = FakeSender([NotSent("no connection")])
    model = FakeClient(["Reply one", "Reply two"])
    assert await turn(db, worker_pool, user.id, sender, model) == 0
    assert await value(db, "SELECT status FROM outbound_messages") == "draft"

    await incoming(worker_pool, PHONE, "second")
    wait = await turn(db, worker_pool, user.id, sender, model)
    assert 0 < wait <= 5 and len(model.calls) == 1 and len(sender.sent) == 1

    await db.execute("UPDATE outbound_messages SET next_attempt_at = now()")
    assert await turn(db, worker_pool, user.id, sender, model) == 0
    assert bodies(sender) == ["Reply one", "Reply one", "Reply two"]
    assert await count(db, "outbound_messages WHERE status = 'sent'") == 2


async def test_a_turn_that_lost_the_lock_leaves_nothing_behind(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "hello")

    async def another_worker_takes_over() -> None:
        await take_lock(db, user.id)

    sender, model = FakeSender(), HookedModel(during_call=another_worker_takes_over)
    with pytest.raises(LockLost):
        await turn(db, worker_pool, user.id, sender, model)

    assert sender.sent == [] and await count(db, "outbound_messages") == 0
    assert await count(db, "messages WHERE role = 'assistant'") == 0
    assert await count(db, "events WHERE processed_at IS NULL") == 1


async def test_a_late_answer_and_a_quoted_message_are_noted_for_the_model(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    quoted = await incoming(worker_pool, PHONE, "Kale 5 vage malishu")
    sender, model = FakeSender(), FakeClient()
    await turn(db, worker_pool, user.id, sender, model)
    assert "sent about" not in (model.calls[0].system or "")

    await incoming(
        worker_pool, PHONE, "aa confirm chhe?", reply_to=quoted, sent_ago=timedelta(hours=3)
    )
    await turn(db, worker_pool, user.id, sender, model)
    system = model.calls[1].system or ""
    assert "sent about 3 hours ago" in system
    assert 'a reply to this earlier message: "Kale 5 vage malishu"' in system


async def test_an_admin_message_is_sent_by_the_worker_not_the_api(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    assert await queue_admin_text(worker_pool, phone="919811111111", body="hi") is None
    queued = await queue_admin_text(worker_pool, phone=PHONE, body="A note from the admin")
    assert queued is not None

    claim = await conversations.claim_next(
        db,
        owner="test:1",
        lease_seconds=60,
        quiet_seconds=2.5,
        max_wait_seconds=8,
        close_quiet_seconds=120,
    )
    assert claim is not None and claim.user_id == user.id
    sender, model = FakeSender(), FakeClient()
    await run_turn(turn_deps(worker_pool, sender, model), claim)

    assert bodies(sender) == ["A note from the admin"] and model.calls == []
    assert sender.read == []  # nothing of the user's was read
    sent = await row(db, "SELECT kind, status FROM outbound_messages WHERE id = $1", queued)
    assert tuple(sent) == ("admin", "sent")


async def test_an_admin_message_to_an_invited_user_waits_until_they_write(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await users.invite(db, phone=PHONE)
    await queue_admin_text(worker_pool, phone=PHONE, body="Welcome")
    sender, model = FakeSender(), FakeClient(["Majama"])

    await turn(db, worker_pool, user.id, sender, model)
    assert sender.sent == []  # no 24-hour window yet
    assert await value(db, "SELECT status FROM outbound_messages") == "held"

    await incoming(worker_pool, PHONE, "kem cho")
    await turn(db, worker_pool, user.id, sender, model)
    assert bodies(sender) == ["Welcome", "Majama"]


async def test_a_reply_that_never_reached_the_user_is_not_in_the_history(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "first")
    sender = FakeSender([Rejected(131026, {"message": "undeliverable"})])
    model = FakeClient(["Lost reply", "Second reply"])
    await turn(db, worker_pool, user.id, sender, model)
    assert await value(db, "SELECT status FROM outbound_messages") == "failed"

    await incoming(worker_pool, PHONE, "second")
    await turn(db, worker_pool, user.id, sender, model)
    # The model must not believe it already said "Lost reply".
    assert model.calls[1].messages == [ChatMessage("user", "first\nsecond")]
