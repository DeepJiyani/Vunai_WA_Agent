"""Sessions in the turn and in the claim query (D1, D2)."""

from datetime import timedelta

import asyncpg

from app.db.repos import conversations, sessions, users
from app.db.repos.conversations import Claim
from app.integrations.fake_client import FakeClient
from app.worker.session_work import LEARNING_NOT_BUILT_WAIT
from app.worker.turn import run_turn
from tests.db.helpers import active_user, take_lock, value
from tests.support.chat import incoming, turn_deps
from tests.support.fakes import FakeSender

PHONE = "919800000001"
QUIET_S = 120


SENDER = FakeSender()  # one for the whole file: its message IDs never repeat


async def turn(
    db: asyncpg.Connection, pool: asyncpg.Pool, user_id: int, model: FakeClient | None = None
) -> FakeClient:
    model = model or FakeClient()
    held = await take_lock(db, user_id)
    await run_turn(turn_deps(pool, SENDER, model), held)
    await conversations.release(db, held)
    return model


async def claim(db: asyncpg.Connection) -> Claim | None:
    return await conversations.claim_next(
        db,
        owner="test:1",
        lease_seconds=60,
        quiet_seconds=2.5,
        max_wait_seconds=8,
        close_quiet_seconds=QUIET_S,
    )


async def session_of(db: asyncpg.Connection, text: str) -> int | None:
    return await value(db, "SELECT session_id FROM messages WHERE text = $1", text)


async def quiet_for(db: asyncpg.Connection, user_id: int, seconds: float) -> None:
    """Pretend the user's last message came ``seconds`` ago."""
    await db.execute(
        "UPDATE conversations SET last_user_message_at = now() - make_interval(secs => $2) "
        "WHERE user_id = $1",
        user_id,
        seconds,
    )


async def due_session(
    db: asyncpg.Connection, pool: asyncpg.Pool, text: str, *, hours_ago: float = 3
) -> tuple[users.User, sessions.Session]:
    """A user whose one message was answered ``hours_ago`` and whose session is now due."""
    user = await active_user(db, PHONE)
    await incoming(pool, PHONE, text, sent_ago=timedelta(hours=hours_ago))
    await turn(db, pool, user.id)
    await quiet_for(db, user.id, hours_ago * 3600)
    session = await sessions.newest(db, user.id)
    assert session is not None and session.closed_at is None
    return user, session


# --- D1: messages get their session ---------------------------------------------------


async def test_messages_close_in_time_share_a_session_and_the_reply_joins_it(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "kem cho", sent_ago=timedelta(minutes=10))
    await incoming(worker_pool, PHONE, "aaje su karyu")

    await turn(db, worker_pool, user.id, FakeClient(["Majama chhu!"]))

    first = await session_of(db, "kem cho")
    assert first is not None
    assert await session_of(db, "aaje su karyu") == first
    assert await session_of(db, "Majama chhu!") == first
    session = await sessions.get(db, first)
    assert session is not None and session.closed_at is None
    assert session.close_after == session.last_message_at + timedelta(minutes=45)
    assert session.last_message_at - session.started_at > timedelta(minutes=9)
    assert await value(db, "SELECT count(*) FROM sessions") == 1


async def test_a_message_after_a_long_gap_starts_a_new_session(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "savare", sent_ago=timedelta(minutes=50))
    await turn(db, worker_pool, user.id, FakeClient(["Good morning"]))
    await incoming(worker_pool, PHONE, "bapore")
    await turn(db, worker_pool, user.id, FakeClient(["Good afternoon"]))

    morning, afternoon = await session_of(db, "savare"), await session_of(db, "bapore")
    assert morning is not None and afternoon is not None and morning != afternoon
    assert await session_of(db, "Good morning") == morning
    assert await session_of(db, "Good afternoon") == afternoon
    newest = await sessions.newest(db, user.id)
    assert newest is not None and newest.id == afternoon


async def test_a_message_after_a_closed_session_starts_a_new_one(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "first", sent_ago=timedelta(minutes=5))
    await turn(db, worker_pool, user.id)
    first = await session_of(db, "first")
    assert first is not None
    await sessions.close(db, first, summary="A short hello.")

    await incoming(worker_pool, PHONE, "second")
    await turn(db, worker_pool, user.id)

    assert await session_of(db, "second") != first


async def test_old_messages_get_their_sessions_on_the_first_turn(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    """Messages from before sessions existed: two evenings and their replies."""
    user = await active_user(db, PHONE)
    for text, role, hours_ago in (
        ("old question", "user", 30.0),
        ("old answer", "assistant", 29.99),
        ("old thanks", "user", 29.9),
        ("yesterday", "user", 5.0),
        ("yesterday's answer", "assistant", 4.99),
    ):
        await db.execute(
            "INSERT INTO messages (user_id, role, type, text, sent_at, created_at) "
            "VALUES ($1, $2, 'text', $3, "
            "CASE WHEN $2 = 'user' THEN now() - make_interval(secs => $4) END, "
            "now() - make_interval(secs => $4))",
            user.id,
            role,
            text,
            hours_ago * 3600,
        )
    await incoming(worker_pool, PHONE, "today")

    await turn(db, worker_pool, user.id, FakeClient(["today's answer"]))

    by_text = {
        r["text"]: r["session_id"] for r in await db.fetch("SELECT text, session_id FROM messages")
    }
    assert None not in by_text.values()
    assert by_text["old question"] == by_text["old answer"] == by_text["old thanks"]
    assert by_text["yesterday"] == by_text["yesterday's answer"]
    assert by_text["today"] == by_text["today's answer"]
    assert len(set(by_text.values())) == 3
    assert await value(db, "SELECT count(*) FROM sessions WHERE close_after <= now()") == 2


# --- D2: due sessions in the claim query, and the close without a model call -------------


async def test_a_due_session_is_claimed_only_after_two_minutes_of_quiet(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user, _ = await due_session(db, worker_pool, "ok")

    await quiet_for(db, user.id, QUIET_S - 30)
    assert await claim(db) is None
    await quiet_for(db, user.id, QUIET_S + 1)
    claimed = await claim(db)
    assert claimed is not None and claimed.user_id == user.id


async def test_a_session_that_is_not_due_is_not_claimed(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "ok", sent_ago=timedelta(minutes=40))
    await turn(db, worker_pool, user.id)
    await quiet_for(db, user.id, 40 * 60)

    assert await claim(db) is None  # the session is open for 5 more minutes


async def test_a_waiting_message_comes_before_any_due_session(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    sleeper, _ = await due_session(db, worker_pool, "ok")
    writer = await active_user(db, "919800000002")
    await incoming(worker_pool, "919800000002", "kem cho")

    first, second = await claim(db), await claim(db)

    assert first is not None and first.user_id == writer.id
    assert second is not None and second.user_id == sleeper.id


async def test_a_session_with_nothing_to_learn_is_closed_without_a_model_call(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user, session = await due_session(db, worker_pool, "ok")

    model = await turn(db, worker_pool, user.id)

    assert model.calls == []
    closed = await sessions.get(db, session.id)
    assert closed is not None and closed.closed_at is not None
    assert (closed.summary, closed.close_error) == (None, "nothing to learn")
    assert await claim(db) is None  # nothing is left to do for this user


async def test_the_session_of_a_blocked_user_is_closed_without_a_model_call(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user, session = await due_session(
        db, worker_pool, "mari ben Rajkot ma rahe chhe ane hu Surat ma"
    )
    await users.set_status(db, phone=PHONE, status="blocked")

    model = await turn(db, worker_pool, user.id)

    assert model.calls == []
    closed = await sessions.get(db, session.id)
    assert closed is not None and closed.close_error == "user is not served"


async def test_a_session_with_something_to_learn_waits_and_is_not_claimed_again_at_once(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    """Until the summary and facts exist (build step 10), such a session stays open."""
    user, session = await due_session(
        db, worker_pool, "mari ben Rajkot ma rahe chhe ane hu Surat ma"
    )

    model = await turn(db, worker_pool, user.id)

    assert model.calls == []
    waiting = await sessions.get(db, session.id)
    assert waiting is not None and waiting.closed_at is None and waiting.close_attempts == 0
    now = await value(db, "SELECT now()")
    assert waiting.close_after > now + LEARNING_NOT_BUILT_WAIT - timedelta(minutes=1)
    assert await claim(db) is None


async def test_a_message_that_came_meanwhile_is_answered_before_the_close(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user, session = await due_session(db, worker_pool, "ok")
    await incoming(worker_pool, PHONE, "pacho aavyo")

    model = await turn(db, worker_pool, user.id)

    assert len(model.calls) == 1  # the turn answered the message
    still_open = await sessions.get(db, session.id)
    assert still_open is not None and still_open.closed_at is None
    assert await session_of(db, "pacho aavyo") != session.id  # three hours later: a new session
