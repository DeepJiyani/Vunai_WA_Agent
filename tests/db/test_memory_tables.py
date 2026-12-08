"""The Phase 2 tables and their repos: sessions, memories, embeddings, deleted contacts (D21)."""

from datetime import UTC, datetime, timedelta

import asyncpg
import pytest

from app.db.repos import deleted_contacts, memories, memory_embeddings, sessions, users
from app.integrations.fake_client import fake_embedding
from tests.db.helpers import active_user, row, value

T0 = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
GAP = timedelta(minutes=45)
MODEL = "embedding-test"


async def open_session(db: asyncpg.Connection, user_id: int, started_at: datetime = T0):
    return await sessions.create(
        db, user_id=user_id, started_at=started_at, close_after=started_at + GAP
    )


async def add_fact(db: asyncpg.Connection, user_id: int, text: str, importance: int = 3):
    fact = await memories.add(db, user_id=user_id, kind="fact", text=text, importance=importance)
    await memory_embeddings.save(db, memory_id=fact.id, model=MODEL, embedding=fake_embedding(text))
    return fact


# --- sessions ----------------------------------------------------------------------


async def test_a_new_session_starts_open_and_is_the_newest(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    assert await sessions.newest(db, user.id) is None

    first = await open_session(db, user.id)
    second = await open_session(db, user.id, T0 + timedelta(hours=2))

    assert first.last_message_at == T0 and first.close_after == T0 + GAP
    assert first.closed_at is None and first.close_attempts == 0 and first.summary is None
    assert await sessions.newest(db, user.id) == second
    assert await sessions.get(db, first.id) == first
    assert await sessions.get(db, 999_999) is None


async def test_a_later_message_moves_the_close_and_times_never_go_back(
    db: asyncpg.Connection,
) -> None:
    user = await active_user(db)
    session = await open_session(db, user.id)
    later = T0 + timedelta(minutes=10)

    await sessions.extend(db, session.id, last_message_at=later, close_after=later + GAP)
    await sessions.extend(db, session.id, last_message_at=T0, close_after=T0 + GAP)  # out of order

    after = await sessions.get(db, session.id)
    assert after is not None
    assert (after.last_message_at, after.close_after) == (later, later + GAP)


async def test_the_oldest_due_session_comes_first(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    now = await value(db, "SELECT now()")
    old = await open_session(db, user.id, now - timedelta(hours=3))
    newer = await open_session(db, user.id, now - timedelta(hours=1))
    await open_session(db, user.id, now)  # its close is 45 minutes away

    assert await sessions.next_due(db, user.id) == old
    assert await sessions.close(db, old.id, summary="Talked about the exam.")
    due = await sessions.next_due(db, user.id)
    assert due is not None and due.id == newer.id
    assert await sessions.close(db, newer.id, summary=None, error="three failed attempts")
    assert await sessions.next_due(db, user.id) is None


async def test_a_second_close_changes_nothing(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    session = await open_session(db, user.id)

    assert await sessions.close(db, session.id, summary="First.")
    assert not await sessions.close(db, session.id, summary="Second.")

    closed = await sessions.get(db, session.id)
    assert closed is not None and closed.summary == "First." and closed.closed_at is not None


async def test_a_close_attempt_is_counted_unless_it_waits_for_the_quota(
    db: asyncpg.Connection,
) -> None:
    user = await active_user(db)
    session = await open_session(db, user.id)
    retry_at, reset_at = T0 + timedelta(hours=5), T0 + timedelta(hours=9)

    assert await sessions.count_close_attempt(db, session.id, retry_at=retry_at) == 1
    assert await sessions.count_close_attempt(db, session.id, retry_at=retry_at) == 2
    after = await sessions.get(db, session.id)
    assert after is not None and after.close_after == retry_at and after.close_attempts == 2

    await sessions.wait_to_close(db, session.id, until=reset_at)
    after = await sessions.get(db, session.id)
    assert after is not None and after.close_after == reset_at and after.close_attempts == 1

    await sessions.close(db, session.id, summary="Done.")
    assert await sessions.count_close_attempt(db, session.id, retry_at=retry_at) == 0  # closed


async def test_a_fold_is_saved_and_clears_the_failure_count(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    session = await open_session(db, user.id)

    assert await sessions.count_fold_failure(db, session.id) == 1
    assert await sessions.count_fold_failure(db, session.id) == 2
    await sessions.save_fold(
        db, session.id, rolling_summary="Earlier: the trip.", folded_through_id=42
    )

    after = await sessions.get(db, session.id)
    assert after is not None
    assert (after.rolling_summary, after.folded_through_id, after.fold_failures) == (
        "Earlier: the trip.",
        42,
        0,
    )


async def test_a_message_keeps_its_row_when_its_session_goes(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    session = await open_session(db, user.id)
    message_id = await value(
        db,
        "INSERT INTO messages (user_id, role, type, text, session_id) "
        "VALUES ($1, 'assistant', 'text', 'hello', $2) RETURNING id",
        user.id,
        session.id,
    )
    await db.execute("DELETE FROM sessions WHERE id = $1", session.id)
    assert await value(db, "SELECT session_id FROM messages WHERE id = $1", message_id) is None


# --- memories ----------------------------------------------------------------------


async def test_facts_come_most_important_first(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    await memories.add(db, user_id=user.id, kind="fact", text="Has an exam on Friday", importance=2)
    await memories.add(db, user_id=user.id, kind="profile", text="Name is મીરા", importance=5)
    await memories.add(
        db, user_id=user.id, kind="preference", text="Wants short answers", importance=4
    )

    everything = await memories.list_for_user(db, user.id)
    assert [m.importance for m in everything] == [5, 4, 2]
    assert everything[0].text == "Name is મીરા"  # names keep their script
    about_the_user = await memories.list_for_user(db, user.id, ("profile", "preference"))
    assert [m.kind for m in about_the_user] == ["profile", "preference"]
    assert await memories.count(db, user.id) == 3


@pytest.mark.parametrize(
    ("kind", "text", "importance"),
    [
        ("secret", "x", 3),
        ("fact", "", 3),
        ("fact", "x" * 301, 3),
        ("fact", "x", 0),
        ("fact", "x", 6),
    ],
)
async def test_the_table_refuses_a_fact_outside_its_limits(
    db: asyncpg.Connection, kind: str, text: str, importance: int
) -> None:
    user = await active_user(db)
    with pytest.raises(asyncpg.CheckViolationError):
        await memories.add(db, user_id=user.id, kind=kind, text=text, importance=importance)  # type: ignore[arg-type]


async def test_a_replaced_fact_changes_in_place_and_loses_its_old_vector(
    db: asyncpg.Connection,
) -> None:
    user = await active_user(db)
    other = await active_user(db, phone="919800000002")
    fact = await add_fact(db, user.id, "Lives in Surat")

    replaced = await memories.replace(
        db, fact.id, user_id=user.id, kind="fact", text="Lives in Rajkot", importance=4
    )

    assert replaced
    after = (await memories.list_for_user(db, user.id))[0]
    assert (after.id, after.text, after.importance) == (fact.id, "Lives in Rajkot", 4)
    assert after.updated_at >= fact.updated_at
    assert await value(db, "SELECT count(*) FROM memory_embeddings") == 0
    # Another user's fact cannot be replaced.
    assert not await memories.replace(
        db, fact.id, user_id=other.id, kind="fact", text="Stolen", importance=1
    )
    assert (await memories.list_for_user(db, user.id))[0].text == "Lives in Rajkot"


# --- embeddings: the vector type in a throwaway schema ------------------------------


async def test_the_closest_facts_come_first_with_their_similarity(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    sister = await add_fact(db, user.id, "Sister મિહિર lives in Rajkot")
    await add_fact(db, user.id, "Has an exam tomorrow morning at nine")
    await memories.add(db, user_id=user.id, kind="profile", text="Lives in Rajkot", importance=5)

    found = await memory_embeddings.closest(
        db,
        user_id=user.id,
        model=MODEL,
        embedding=fake_embedding("where does મિહિર live, in Rajkot?"),
        limit=8,
    )

    assert [scored.memory.id for scored in found][0] == sister.id
    assert len(found) == 2  # profile facts are not searched: they are always included
    assert found[0].similarity > found[1].similarity
    assert 0.5 < found[0].similarity <= 1.0


async def test_a_search_never_returns_another_users_facts(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    other = await active_user(db, phone="919800000002")
    await add_fact(db, other.id, "Sister lives in Rajkot")

    found = await memory_embeddings.closest(
        db,
        user_id=user.id,
        model=MODEL,
        embedding=fake_embedding("Sister lives in Rajkot"),
        limit=8,
    )
    assert found == []


async def test_vectors_of_another_model_or_size_are_not_compared(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    fact = await add_fact(db, user.id, "Sister lives in Rajkot")
    query = fake_embedding("Sister lives in Rajkot")

    other_model = await memory_embeddings.closest(
        db, user_id=user.id, model="another-model", embedding=query, limit=8
    )
    other_size = await memory_embeddings.closest(
        db, user_id=user.id, model=MODEL, embedding=query[:32], limit=8
    )
    assert other_model == [] and other_size == []

    # A new vector for the same fact and model replaces the old one.
    await memory_embeddings.save(db, memory_id=fact.id, model=MODEL, embedding=query[:32])
    stored = await row(
        db, "SELECT dimensions, vector_dims(embedding) AS size FROM memory_embeddings"
    )
    assert (stored["dimensions"], stored["size"]) == (32, 32)


async def test_missing_lists_the_facts_without_a_vector_for_the_model(
    db: asyncpg.Connection,
) -> None:
    user = await active_user(db)
    other = await active_user(db, phone="919800000002")
    embedded = await add_fact(db, user.id, "Sister lives in Rajkot")
    bare = await memories.add(
        db, user_id=user.id, kind="profile", text="Name is Meera", importance=5
    )
    others = await memories.add(db, user_id=other.id, kind="fact", text="Has a dog", importance=2)

    async def missing(model: str, dimensions: int = 64, user_id: int | None = None) -> list[int]:
        found = await memory_embeddings.missing(
            db, model=model, dimensions=dimensions, limit=10, user_id=user_id
        )
        return [memory.id for memory in found]

    assert await missing(MODEL) == [bare.id, others.id]
    assert await missing(MODEL, user_id=user.id) == [bare.id]
    assert await missing("new-model") == [embedded.id, bare.id, others.id]
    assert await missing(MODEL, dimensions=768) == [embedded.id, bare.id, others.id]


def test_vector_text_is_what_pgvector_reads() -> None:
    assert memory_embeddings.vector_text([0.5, -1, 1e-7]) == "[0.5,-1.0,1e-07]"


# --- deleted contacts, and what goes with a user ------------------------------------


async def test_a_deleted_contact_is_found_by_either_hash(db: asyncpg.Connection) -> None:
    await deleted_contacts.add(db, phone_hash="p1", wa_user_hash="w1")
    await deleted_contacts.add(db, phone_hash="p1", wa_user_hash=None)  # already there
    await deleted_contacts.add(db, phone_hash=None, wa_user_hash="w2")

    assert await deleted_contacts.exists(db, phone_hash="p1")
    assert await deleted_contacts.exists(db, wa_user_hash="w1")
    assert await deleted_contacts.exists(db, phone_hash="unknown", wa_user_hash="w2")
    assert not await deleted_contacts.exists(db, phone_hash="p2", wa_user_hash="w3")
    assert not await deleted_contacts.exists(db)
    assert await value(db, "SELECT count(*) FROM deleted_contacts") == 2

    assert await deleted_contacts.remove(db, phone_hash="p1") == 1
    assert not await deleted_contacts.exists(db, phone_hash="p1", wa_user_hash="w1")
    with pytest.raises(ValueError, match="hash"):
        await deleted_contacts.add(db, phone_hash=None, wa_user_hash=None)


async def test_sessions_facts_and_vectors_go_with_their_user(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    keeper = await active_user(db, phone="919800000002")
    await open_session(db, user.id)
    await add_fact(db, user.id, "Sister lives in Rajkot")
    await add_fact(db, keeper.id, "Has a dog")
    await deleted_contacts.add(db, phone_hash="p1", wa_user_hash=None)

    await db.execute("DELETE FROM users WHERE id = $1", user.id)

    for table in ("sessions", "memories", "memory_embeddings"):
        assert await value(db, f"SELECT count(*) FROM {table}") == (0 if table == "sessions" else 1)
    assert await deleted_contacts.exists(db, phone_hash="p1")  # the marker outlives the user


async def test_the_new_status_and_the_pending_command(db: asyncpg.Connection) -> None:
    user = await active_user(db)

    stopped = await users.set_status(db, phone="919800000001", status="stopped")
    assert stopped is not None and stopped.status == "stopped"
    assert "stopped" not in users.SERVED_STATUSES

    await db.execute(
        "UPDATE conversations SET pending_command = 'delete', "
        "pending_command_expires_at = now() + interval '10 minutes' WHERE user_id = $1",
        user.id,
    )
    with pytest.raises(asyncpg.CheckViolationError):
        await db.execute(
            "UPDATE conversations SET pending_command = 'format' WHERE user_id = $1", user.id
        )
