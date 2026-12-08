"""The close of a session: its summary and facts, the waits after a failure, and
what the next conversation remembers (D3 to D6)."""

from datetime import timedelta
from typing import Any

import asyncpg
import pytest

from app.core.exceptions import GeminiIntegrationError
from app.db.repos import conversations, memories, memory_embeddings, sessions, users
from app.db.repos.conversations import Claim, LockLost
from app.integrations.fake_client import FAKE_MODEL, FakeClient, fake_embedding
from app.integrations.llm_limiter import DailyLimitReached
from app.memory.close import close_session
from app.worker.session_work import CLOSE_RETRY_WAITS
from app.worker.turn import run_turn
from tests.db.helpers import active_user, take_lock, value
from tests.support.chat import EMBEDDING_DIMENSIONS, fake_embedder, incoming, turn_deps
from tests.support.fakes import ClosingModel, FakeSender

PHONE = "919800000001"
SENDER = FakeSender()  # one for the whole file: its message IDs never repeat
TOLD = "maru naam મીરા chhe, hu Rajkot ma rahu chhu ane 18 tarikhe mari exam chhe"
SUMMARY = "The user મીરા lives in Rajkot and has an exam on 18 December 2026."
NAME = {"action": "add", "kind": "profile", "text": "Name is મીરા", "importance": 5}
EXAM = {
    "action": "add",
    "kind": "fact",
    "text": "Has an exam on 18 December 2026",
    "importance": 3,
}
BUSY = GeminiIntegrationError("busy", status_code=503)


async def turn(db: asyncpg.Connection, pool: asyncpg.Pool, user_id: int, model: FakeClient) -> None:
    held = await take_lock(db, user_id)
    await run_turn(turn_deps(pool, SENDER, model), held)
    await conversations.release(db, held)


async def claim(db: asyncpg.Connection) -> Claim | None:
    return await conversations.claim_next(
        db,
        owner="test:1",
        lease_seconds=60,
        quiet_seconds=2.5,
        max_wait_seconds=8,
        close_quiet_seconds=120,
    )


async def due_session(
    db: asyncpg.Connection, pool: asyncpg.Pool, text: str = TOLD, reply: str = "Saras, મીરા!"
) -> tuple[users.User, sessions.Session]:
    """A user whose one message was answered three hours ago; the session is now due."""
    user = await active_user(db, PHONE)
    await incoming(pool, PHONE, text, sent_ago=timedelta(hours=3))
    await turn(db, pool, user.id, FakeClient([reply]))
    await db.execute(
        "UPDATE conversations SET last_user_message_at = now() - interval '3 hours' "
        "WHERE user_id = $1",
        user.id,
    )
    session = await sessions.newest(db, user.id)
    assert session is not None and session.closed_at is None
    return user, session


async def due_again(db: asyncpg.Connection, session_id: int) -> None:
    await db.execute("UPDATE sessions SET close_after = now() WHERE id = $1", session_id)


async def reloaded(db: asyncpg.Connection, session_id: int) -> sessions.Session:
    session = await sessions.get(db, session_id)
    assert session is not None
    return session


async def wait_left(db: asyncpg.Connection, session: sessions.Session) -> timedelta:
    return session.close_after - await value(db, "SELECT now()")


def vector_of(text: str) -> list[float]:
    return fake_embedding(text, EMBEDDING_DIMENSIONS)


async def likeness(db: asyncpg.Connection, memory_id: int, text: str) -> float:
    """Cosine similarity of the fact's stored vector and the vector of ``text``."""
    return await value(
        db,
        "SELECT 1 - (embedding <=> $2::vector) FROM memory_embeddings WHERE memory_id = $1",
        memory_id,
        memory_embeddings.vector_text(vector_of(text)),
    )


async def facts_of(db: asyncpg.Connection, user_id: int) -> list[tuple[Any, ...]]:
    stored = await memories.list_for_user(db, user_id)
    return [(m.kind, m.text, m.importance, m.source_session_id) for m in stored]


# --- D3: what a close saves -----------------------------------------------------------


async def test_a_close_saves_the_summary_and_the_facts_and_closes_the_session(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user, session = await due_session(db, worker_pool)
    model = ClosingModel(SUMMARY, [NAME, EXAM])

    await turn(db, worker_pool, user.id, model)

    closed = await reloaded(db, session.id)
    assert closed.closed_at is not None and closed.close_error is None
    assert closed.summary == SUMMARY and closed.close_attempts == 1
    assert await facts_of(db, user.id) == [
        ("profile", "Name is મીરા", 5, session.id),
        ("fact", "Has an exam on 18 December 2026", 3, session.id),
    ]
    assert len(model.summaries) == 1 and len(model.extractions) == 1 and model.chats == []
    # Both new facts got their vector, in one request.
    assert [len(call.texts) for call in model.embed_calls] == [2]
    assert await value(db, "SELECT count(*) FROM memory_embeddings") == 2
    assert SENDER.sent[-1].body == "Saras, મીરા!"  # a close sends nothing
    calls = await db.fetch(
        "SELECT purpose, status, user_id FROM llm_calls WHERE purpose <> 'chat' ORDER BY id"
    )
    assert [tuple(call) for call in calls] == [("memory", "ok", user.id)] * 2 + [
        ("embed", "ok", user.id)
    ]
    assert await claim(db) is None  # nothing is left to do for this user


async def test_the_summary_sees_both_sides_and_the_extractor_only_the_user(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user, _ = await due_session(db, worker_pool)
    model = ClosingModel()

    await turn(db, worker_pool, user.id, model)

    summary_request = model.summaries[0].messages[0].content
    assert f"User: {TOLD}\nAssistant: Saras, મીરા!" in summary_request
    facts_request = model.extractions[0].messages[0].content
    assert TOLD in facts_request and "FACTS ALREADY STORED\n(none)" in facts_request
    assert "Saras" not in facts_request and "Assistant" not in facts_request  # no bot reply


async def test_a_replaced_fact_changes_in_place_and_gets_the_embedding_of_its_new_text(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user, session = await due_session(
        db, worker_pool, "hu have Surat ma rahu chhu, Rajkot chhodi didhu"
    )
    name = await memories.add(
        db, user_id=user.id, kind="profile", text="Name is મીરા", importance=5
    )
    city = await memories.add(
        db, user_id=user.id, kind="profile", text="Lives in Rajkot", importance=4
    )
    for fact in (name, city):
        await memory_embeddings.save(
            db, memory_id=fact.id, model=FAKE_MODEL, embedding=vector_of(fact.text)
        )
    moved = {
        "action": "replace",
        "replaces": 2,  # the facts are shown most important first: the city is number 2
        "kind": "profile",
        "text": "Lives in Surat",
        "importance": 4,
    }
    model = ClosingModel(SUMMARY, [moved])

    await turn(db, worker_pool, user.id, model)

    assert "2. [profile, importance 4] Lives in Rajkot" in model.extractions[0].messages[0].content
    assert await facts_of(db, user.id) == [
        ("profile", "Name is મીરા", 5, None),
        ("profile", "Lives in Surat", 4, session.id),
    ]
    assert await value(db, "SELECT id FROM memories WHERE text = 'Lives in Surat'") == city.id
    # Only the changed fact is embedded again, and its vector is that of the new text.
    assert [(call.texts, call.task) for call in model.embed_calls] == [
        (["Lives in Surat"], "document")
    ]
    assert await likeness(db, city.id, "Lives in Surat") > 0.999
    assert await likeness(db, city.id, "Lives in Rajkot") < 0.9
    assert await likeness(db, name.id, "Name is મીરા") > 0.999


async def test_a_second_close_of_the_same_session_does_nothing(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user, session = await due_session(db, worker_pool)
    held = await take_lock(db, user.id)

    async def close(summary: str):
        return await close_session(
            worker_pool,
            held,
            session,
            utility=(model := ClosingModel(summary, [NAME])),
            model=FAKE_MODEL,
            embedder=fake_embedder(worker_pool, model),
            timezone=user.timezone,
        )

    first, second = await close("First."), await close("Second.")

    assert (first.closed, first.summarised, first.added, first.embedded) == (True, True, 1, 1)
    assert (second.closed, second.added, second.embedded) == (False, 0, 0)
    assert (await reloaded(db, session.id)).summary == "First."
    assert await memories.count(db, user.id) == 1


# --- D4: when a close fails -------------------------------------------------------------


async def test_a_failed_close_waits_2_then_10_minutes_and_the_third_failure_ends_it(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user, session = await due_session(db, worker_pool)
    model = ClosingModel(BUSY, [NAME])

    for attempt, wait in enumerate(CLOSE_RETRY_WAITS[:2], start=1):
        await turn(db, worker_pool, user.id, model)

        waiting = await reloaded(db, session.id)
        assert waiting.closed_at is None and waiting.close_attempts == attempt
        assert wait - timedelta(seconds=10) < await wait_left(db, waiting) <= wait
        assert await claim(db) is None  # not claimed again at once
        await due_again(db, session.id)
    assert CLOSE_RETRY_WAITS[:2] == (timedelta(minutes=2), timedelta(minutes=10))

    await turn(db, worker_pool, user.id, model)

    closed = await reloaded(db, session.id)
    assert closed.closed_at is not None and closed.summary is None
    assert closed.close_error == "no summary after 3 attempts (GEMINI_API_ERROR)"
    assert await memories.count(db, user.id) == 0  # the facts of a failed close are not kept
    assert len(model.summaries) == 3
    assert await claim(db) is None


async def test_facts_that_cannot_be_read_fail_the_close_and_the_summary_is_not_saved(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user, session = await due_session(db, worker_pool)

    await turn(db, worker_pool, user.id, ClosingModel(SUMMARY, "this is not JSON"))

    waiting = await reloaded(db, session.id)
    assert waiting.closed_at is None and waiting.summary is None and waiting.close_attempts == 1

    await due_again(db, session.id)
    await turn(db, worker_pool, user.id, ClosingModel(SUMMARY, [NAME]))  # the next try works

    closed = await reloaded(db, session.id)
    assert closed.summary == SUMMARY and closed.close_error is None and closed.close_attempts == 2
    assert await memories.count(db, user.id) == 1


async def test_a_third_attempt_that_died_half_way_is_ended_without_a_model_call(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user, session = await due_session(db, worker_pool)
    await db.execute("UPDATE sessions SET close_attempts = 2 WHERE id = $1", session.id)

    async def lose_the_lock() -> None:
        await db.execute(
            "UPDATE conversations SET lock_token = lock_token + 1 WHERE user_id = $1", user.id
        )

    held = await take_lock(db, user.id)
    model = ClosingModel(SUMMARY, [NAME], during_close=lose_the_lock)
    with pytest.raises(LockLost):
        await run_turn(turn_deps(worker_pool, SENDER, model), held)

    # The lock was lost during the close: nothing of it was written, and the third
    # attempt is counted with its wait of one hour.
    waiting = await reloaded(db, session.id)
    assert waiting.closed_at is None and waiting.summary is None and waiting.close_attempts == 3
    assert timedelta(minutes=59) < await wait_left(db, waiting) <= timedelta(hours=1)
    assert await memories.count(db, user.id) == 0
    await db.execute("UPDATE conversations SET lock_expires_at = NULL WHERE user_id = $1", user.id)
    assert await claim(db) is None

    await due_again(db, session.id)
    again = ClosingModel(SUMMARY, [NAME])
    await turn(db, worker_pool, user.id, again)

    closed = await reloaded(db, session.id)
    assert again.calls == []
    assert closed.closed_at is not None and closed.close_error == "no summary after 3 attempts"


async def test_a_used_up_day_waits_for_the_reset_and_does_not_count_as_an_attempt(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user, session = await due_session(db, worker_pool)
    resets_at = await value(db, "SELECT date_trunc('second', now()) + interval '5 hours'")
    model = ClosingModel(SUMMARY, DailyLimitReached(FAKE_MODEL, resets_at))

    await turn(db, worker_pool, user.id, model)

    waiting = await reloaded(db, session.id)
    assert waiting.closed_at is None and waiting.close_attempts == 0
    assert waiting.close_after == resets_at + timedelta(minutes=1)
    assert await memories.count(db, user.id) == 0
    assert await claim(db) is None


# --- D5: a close and a new message ------------------------------------------------------


async def test_a_message_that_arrives_during_the_close_is_answered_after_it_in_a_new_session(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user, session = await due_session(db, worker_pool)

    async def user_writes() -> None:
        await incoming(worker_pool, PHONE, "pachi aavi gai")

    model = ClosingModel(SUMMARY, [NAME], during_close=user_writes)
    await turn(db, worker_pool, user.id, model)

    assert (await reloaded(db, session.id)).summary == SUMMARY
    assert model.chats == []  # the close finished first

    model.queue("Welcome back!")
    await turn(db, worker_pool, user.id, model)

    assert SENDER.sent[-1].body == "Welcome back!"
    new_session = await value(db, "SELECT session_id FROM messages WHERE text = 'pachi aavi gai'")
    assert new_session is not None and new_session != session.id
    assert (await reloaded(db, new_session)).closed_at is None


# --- D6: what the next conversation remembers ---------------------------------------------


async def test_after_a_close_the_next_session_has_the_facts_and_the_summary_not_the_messages(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user, _ = await due_session(db, worker_pool)
    model = ClosingModel(SUMMARY, [EXAM, NAME])
    await turn(db, worker_pool, user.id, model)

    await incoming(worker_pool, PHONE, "exam mate tips aap")
    model.queue("Chokkas, મીરા.")
    await turn(db, worker_pool, user.id, model)

    call = model.chats[-1]
    assert [message.content for message in call.messages] == ["exam mate tips aap"]
    system = call.system or ""
    assert "About them:\n- Name is મીરા\n" in system
    assert "May matter now:\n- Has an exam on 18 December 2026\n" in system
    assert f"Previous conversation, 3 hours ago: {SUMMARY}" in system
    assert TOLD not in system and "Saras" not in system  # none of the old raw messages
    assert system.index("WHAT YOU REMEMBER") < system.rindex("THIS TURN")
