"""Retention (D18): housekeeping deletes old messages of closed sessions with their
inbox entries and send records; what was learned from them stays."""

import asyncpg

from app.db.repos import events, messages, outbound
from app.integrations.fake_client import FakeClient
from app.scheduler.handlers import handlers, schedule_housekeeping
from app.scheduler.jobs_loop import JobsLoop
from tests.db.helpers import active_user, value
from tests.support.chat import fake_embedder

OLD = 91  # days; the retention time in these tests is 90
RECENT = 89


async def count(db: asyncpg.Connection, sql: str, *args: object) -> int:
    return await value(db, f"SELECT count(*) FROM {sql}", *args)


async def a_session(db: asyncpg.Connection, user_id: int, *, closed: bool) -> int:
    return await value(
        db,
        """
        INSERT INTO sessions (user_id, started_at, last_message_at, close_after, closed_at, summary)
        VALUES ($1, now(), now(), now(),
                CASE WHEN $2 THEN now() END,
                CASE WHEN $2 THEN 'They talked about the exam.' END)
        RETURNING id
        """,
        user_id,
        closed,
    )


async def a_message(
    db: asyncpg.Connection,
    user_id: int,
    *,
    days_old: int,
    session_id: int | None = None,
    handled: bool = True,
) -> int:
    """A message of the user with its inbox entry."""
    message_id = await value(
        db,
        """
        INSERT INTO messages (user_id, role, type, text, session_id, created_at)
        VALUES ($1, 'user', 'text', 'kem cho', $2, now() - make_interval(days => $3))
        RETURNING id
        """,
        user_id,
        session_id,
        days_old,
    )
    await db.execute(
        """
        INSERT INTO events (user_id, kind, message_id, created_at, processed_at)
        VALUES ($1, 'message', $2, now() - make_interval(days => $3),
                CASE WHEN $4 THEN now() - make_interval(days => $3) END)
        """,
        user_id,
        message_id,
        days_old,
        handled,
    )
    return message_id


async def a_reply(db: asyncpg.Connection, user_id: int, *, days_old: int, session_id: int) -> int:
    """One of our replies with its send record."""
    message_id = await value(
        db,
        """
        INSERT INTO messages (user_id, role, type, text, session_id, created_at)
        VALUES ($1, 'assistant', 'text', 'majama', $2, now() - make_interval(days => $3))
        RETURNING id
        """,
        user_id,
        session_id,
        days_old,
    )
    await db.execute(
        """
        INSERT INTO outbound_messages (user_id, message_id, kind, body, status, created_at)
        VALUES ($1, $2, 'reply', 'majama', 'read', now() - make_interval(days => $3))
        """,
        user_id,
        message_id,
        days_old,
    )
    return message_id


async def a_fixed_text(
    db: asyncpg.Connection, user_id: int, *, days_old: int, status: str = "sent"
) -> None:
    await db.execute(
        """
        INSERT INTO outbound_messages (user_id, kind, body, status, created_at)
        VALUES ($1, 'fallback', 'Sorry', $2, now() - make_interval(days => $3))
        """,
        user_id,
        status,
        days_old,
    )


async def an_event_without_a_message(
    db: asyncpg.Connection, user_id: int, *, days_old: int, handled: bool
) -> None:
    await db.execute(
        """
        INSERT INTO events (user_id, kind, created_at, processed_at)
        VALUES ($1, 'job_done', now() - make_interval(days => $2),
                CASE WHEN $3 THEN now() - make_interval(days => $2) END)
        """,
        user_id,
        days_old,
        handled,
    )


async def run_retention(db: asyncpg.Connection, *, days: int = 90) -> tuple[int, int, int]:
    return (
        await messages.delete_older_than(db, days=days),
        await outbound.delete_older_than(db, days=days),
        await events.delete_handled_older_than(db, days=days),
    )


async def test_housekeeping_deletes_old_rows_of_a_closed_session_and_keeps_what_was_learned(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db)
    session_id = await a_session(db, user.id, closed=True)
    await a_message(db, user.id, days_old=OLD, session_id=session_id)
    await a_reply(db, user.id, days_old=OLD, session_id=session_id)
    await db.execute(
        "INSERT INTO memories (user_id, kind, text, source_session_id) "
        "VALUES ($1, 'fact', 'Has an exam in December.', $2)",
        user.id,
        session_id,
    )
    await db.execute(
        "INSERT INTO memory_embeddings (memory_id, model, dimensions, embedding) "
        "SELECT id, 'fake', 512, array_fill(0.1::real, ARRAY[512])::vector FROM memories"
    )

    await schedule_housekeeping(db)
    every_handler = handlers(fake_embedder(worker_pool, FakeClient()), retention_days=90)
    assert await JobsLoop(worker_pool, every_handler, owner="loop:1").run_due() == 1

    assert await count(db, "messages") == 0
    assert await count(db, "events") == 0
    assert await count(db, "outbound_messages") == 0
    kept = await value(db, "SELECT summary FROM sessions WHERE id = $1", session_id)
    assert kept == "They talked about the exam."
    assert await value(db, "SELECT text FROM memories") == "Has an exam in December."
    assert await count(db, "memory_embeddings") == 1
    assert await count(db, "users") == 1


async def test_rows_of_a_session_that_is_not_closed_stay(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    session_id = await a_session(db, user.id, closed=False)
    await a_message(db, user.id, days_old=OLD, session_id=session_id)
    await a_reply(db, user.id, days_old=OLD, session_id=session_id)

    assert await run_retention(db) == (0, 0, 0)

    assert await count(db, "messages") == 2
    assert await count(db, "events") == 1
    assert await count(db, "outbound_messages") == 1

    await db.execute("UPDATE sessions SET closed_at = now() WHERE id = $1", session_id)
    assert await run_retention(db) == (2, 0, 0)  # once it is closed, they go
    assert await count(db, "events") == 0
    assert await count(db, "outbound_messages") == 0


async def test_rows_younger_than_the_retention_time_stay(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    session_id = await a_session(db, user.id, closed=True)
    old = await a_message(db, user.id, days_old=OLD, session_id=session_id)
    recent = await a_message(db, user.id, days_old=RECENT, session_id=session_id)
    reply = await a_reply(db, user.id, days_old=RECENT, session_id=session_id)

    assert await run_retention(db) == (1, 0, 0)

    left = await db.fetch("SELECT id FROM messages ORDER BY id")
    assert [r["id"] for r in left] == [recent, reply] and old not in (recent, reply)
    assert await count(db, "events") == 1
    assert await count(db, "outbound_messages") == 1

    assert await run_retention(db, days=30) == (2, 0, 0)  # a shorter retention time
    assert await count(db, "messages") == 0


async def test_old_fixed_texts_go_whatever_their_status(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    await a_fixed_text(db, user.id, days_old=OLD)
    await a_fixed_text(db, user.id, days_old=OLD, status="held")  # never went out
    await a_fixed_text(db, user.id, days_old=RECENT)

    assert await run_retention(db) == (0, 2, 0)

    assert await count(db, "outbound_messages") == 1


async def test_an_inbox_entry_without_a_message_goes_only_once_it_is_handled(
    db: asyncpg.Connection,
) -> None:
    user = await active_user(db)
    await an_event_without_a_message(db, user.id, days_old=OLD, handled=True)
    await an_event_without_a_message(db, user.id, days_old=OLD, handled=False)
    await an_event_without_a_message(db, user.id, days_old=RECENT, handled=True)

    assert await run_retention(db) == (0, 0, 1)

    left = await db.fetch("SELECT processed_at IS NULL AS waits FROM events ORDER BY id")
    assert [r["waits"] for r in left] == [True, False]


async def test_a_message_without_a_session_goes_unless_it_still_waits(
    db: asyncpg.Connection,
) -> None:
    user = await active_user(db)
    await a_message(db, user.id, days_old=OLD)  # handled, e.g. while the user was blocked
    waiting = await a_message(db, user.id, days_old=OLD, handled=False)

    assert await run_retention(db) == (1, 0, 0)

    assert await value(db, "SELECT id FROM messages") == waiting
    assert await count(db, "events WHERE processed_at IS NULL") == 1
