"""Which facts a reply gets, and how facts get their vectors (D10 to D13)."""

from datetime import timedelta

import asyncpg
import pytest

from app.core.exceptions import GeminiIntegrationError
from app.db.repos import conversations, memories, memory_embeddings, sessions
from app.db.repos.memories import MemoryKind
from app.integrations.fake_client import FAKE_MODEL, FakeClient, fake_embedding
from app.memory import retrieval
from app.memory.embedder import embed_missing
from app.memory.retrieval import recall
from app.scheduler.handlers import handlers, schedule_housekeeping
from app.scheduler.jobs_loop import JobsLoop
from app.worker.turn import run_turn
from tests.db.helpers import active_user, take_lock, value
from tests.support.chat import EMBEDDING_DIMENSIONS, fake_embedder, incoming, turn_deps
from tests.support.fakes import ClosingModel, FakeSender

PHONE_A, PHONE_B = "919800000001", "919800000002"
SENDER = FakeSender()  # one for the whole file: its message IDs never repeat
BUSY = GeminiIntegrationError("busy", status_code=503)


async def remember(
    db: asyncpg.Connection,
    user_id: int,
    text: str,
    kind: MemoryKind = "fact",
    importance: int = 3,
    *,
    embed: bool = True,
) -> int:
    fact = await memories.add(db, user_id=user_id, kind=kind, text=text, importance=importance)
    if embed:
        vector = fake_embedding(text, EMBEDDING_DIMENSIONS)
        await memory_embeddings.save(db, memory_id=fact.id, model=FAKE_MODEL, embedding=vector)
    return fact.id


def topic(owner: str, number: int) -> str:
    """A fact with words of its own, so only a message with those words is close to it."""
    return f"{owner} topic{number} detail{number} matter{number} thing{number}"


async def many_facts(db: asyncpg.Connection, user_id: int, owner: str) -> None:
    """More facts than fit in their part of the prompt."""
    for number in range(1, 41):
        await remember(db, user_id, topic(owner, number))


# --- D10: all facts while they fit, the closest when they do not ------------------------


async def test_a_few_facts_are_all_offered_without_an_embedding_call(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE_A)
    await remember(db, user.id, "Has a dog named Bruno", importance=2)
    await remember(db, user.id, "Has an exam on 18 December 2026", importance=4)
    await remember(db, user.id, "Wants replies in English", "preference", 5)
    await remember(db, user.id, "Name is મીરા", "profile", 5)
    await remember(db, user.id, "Lives in Surat", "profile", 4)
    model = FakeClient()

    got = await recall(worker_pool, fake_embedder(worker_pool, model), user.id, "kem cho")

    assert got.method == "all" and model.embed_calls == []
    assert got.memories == ["Has an exam on 18 December 2026", "Has a dog named Bruno"]
    # Who the user is and what they prefer: always, most important first, newest first.
    assert got.profile == ["Name is મીરા", "Wants replies in English", "Lives in Surat"]


async def test_with_many_facts_the_ones_closest_to_the_message_are_offered(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE_A)
    await many_facts(db, user.id, "mine")
    await remember(db, user.id, "Name is મીરા", "profile", 5)
    model = FakeClient()
    embedder = fake_embedder(worker_pool, model)

    got = await recall(worker_pool, embedder, user.id, "topic7 detail7 matter7 thing7?")

    assert got.method == "similarity"
    assert got.memories == [topic("mine", 7)]  # every other fact is below the floor
    assert got.profile == ["Name is મીરા"]
    call = model.embed_calls[0]
    assert (call.texts, call.task) == (["topic7 detail7 matter7 thing7?"], "query")
    assert (call.model, call.dimensions) == (FAKE_MODEL, EMBEDDING_DIMENSIONS)

    # A message close to two facts gets both, the closer one first.
    both = "mine topic7 topic7 detail7 matter7 thing7 mine topic9 detail9 matter9 thing9"
    got = await recall(worker_pool, embedder, user.id, both)
    assert got.memories == [topic("mine", 7), topic("mine", 9)]

    # A message about nothing that is stored gets no fact, and still the profile.
    got = await recall(worker_pool, embedder, user.id, "what is the capital of France")
    assert (got.method, got.memories, got.profile) == ("similarity", [], ["Name is મીરા"])


async def test_a_message_too_short_to_mean_anything_is_not_searched(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE_A)
    await many_facts(db, user.id, "mine")
    await remember(db, user.id, "Name is મીરા", "profile", 5)
    model = FakeClient()

    for message in ("ok", "👍", "હા"):
        got = await recall(worker_pool, fake_embedder(worker_pool, model), user.id, message)
        assert (got.method, got.memories, got.profile) == ("none", [], ["Name is મીરા"])
    assert model.embed_calls == []


async def test_a_user_without_facts_gets_none(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE_A)
    got = await recall(worker_pool, fake_embedder(worker_pool, FakeClient()), user.id, "kem cho")
    assert (got.method, got.memories, got.profile) == ("none", [], [])


# --- D11: the search by words when the embedding call fails ------------------------------


async def test_when_the_embedding_call_fails_the_facts_are_searched_by_words(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE_A)
    await many_facts(db, user.id, "mine")
    await remember(db, user.id, "Daughter Kavya started school in June 2026", importance=2)
    await remember(db, user.id, "Sister મિહિર is a doctor in Surat")
    await remember(db, user.id, "Pays the school fee in April", importance=4)
    await remember(db, user.id, "Kavya is a common name", "profile")  # not a "fact": not searched
    model = FakeClient()
    model.embed_error = BUSY
    embedder = fake_embedder(worker_pool, model)

    got = await recall(worker_pool, embedder, user.id, "Kavya ni school fee kyare bharvani?")

    assert got.method == "keywords" and len(model.embed_calls) == 1
    assert got.memories == [
        "Pays the school fee in April",  # two of the words, and the more important one
        "Daughter Kavya started school in June 2026",  # two of the words
    ]

    got = await recall(worker_pool, embedder, user.id, "મિહિર ક્યાં રહે છે?")  # a name in its script
    assert got.memories == ["Sister મિહિર is a doctor in Surat"]

    got = await recall(worker_pool, embedder, user.id, "aaj mausam kaisa hai")
    assert (got.method, got.memories) == ("keywords", [])


async def test_a_slow_embedding_call_is_not_waited_for(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await active_user(db, PHONE_A)
    await many_facts(db, user.id, "mine")
    model = FakeClient()
    model.embed_delay = 2.0
    monkeypatch.setattr(retrieval, "EMBED_TIMEOUT_S", 0.05)

    got = await recall(worker_pool, fake_embedder(worker_pool, model), user.id, "topic7 and more")

    assert got.method == "keywords" and got.memories == [topic("mine", 7)]


# --- D12: two users ---------------------------------------------------------------------


async def chat_prompt(
    db: asyncpg.Connection,
    pool: asyncpg.Pool,
    user_id: int,
    phone: str,
    text: str,
    model: FakeClient,
) -> str:
    """The system prompt of the chat call that answers ``text``."""
    await incoming(pool, phone, text)
    held = await take_lock(db, user_id)
    await run_turn(turn_deps(pool, SENDER, model), held)
    await conversations.release(db, held)
    chats = [call for call in model.calls if call.options.json_schema is None]
    return chats[-1].system or ""


@pytest.mark.parametrize("search", ["similarity", "keywords"])
async def test_one_users_facts_and_summary_never_reach_another_users_prompt(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, search: str
) -> None:
    anna, ben = await active_user(db, PHONE_A), await active_user(db, PHONE_B)
    await many_facts(db, anna.id, "ownera")
    await remember(db, anna.id, "Name is Ownera", "profile", 5)
    old = await sessions.create(
        db,
        user_id=anna.id,
        started_at=await value(db, "SELECT now() - interval '3 hours'"),
        close_after=await value(db, "SELECT now() - interval '2 hours'"),
    )
    await sessions.close(db, old.id, summary="Ownera plans a trip to Zanzibar.")
    await many_facts(db, ben.id, "ownerb")
    await remember(db, ben.id, "Name is Ownerb", "profile", 5)
    model = FakeClient()
    if search == "keywords":
        model.embed_error = BUSY

    # Ben asks with the very words of Anna's fact 7, and of his own.
    prompt = await chat_prompt(
        db, worker_pool, ben.id, PHONE_B, "ownera topic7 detail7 matter7 thing7", model
    )

    assert f"May matter now:\n- {topic('ownerb', 7)}\n" in prompt  # his own fact was found
    assert "About them:\n- Name is Ownerb\n" in prompt
    assert "ownera" not in prompt.lower() and "Zanzibar" not in prompt
    assert "Previous conversation" not in prompt  # Ben has none

    # And Anna gets hers.
    prompt = await chat_prompt(
        db, worker_pool, anna.id, PHONE_A, "ownerb topic7 detail7 matter7 thing7", model
    )
    assert f"May matter now:\n- {topic('ownera', 7)}\n" in prompt
    assert "Previous conversation, 3 hours ago: Ownera plans a trip to Zanzibar." in prompt
    assert "ownerb" not in prompt.lower()


# --- D13: facts get their vectors ---------------------------------------------------------


async def test_housekeeping_embeds_the_facts_without_a_vector_of_the_current_model(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE_A)
    done = await remember(db, user.id, "Has a dog named Bruno")
    old_model = await remember(db, user.id, "Lives in Surat", "profile", embed=False)
    await memory_embeddings.save(
        db, memory_id=old_model, model="an-older-model", embedding=fake_embedding("Lives in Surat")
    )
    never = await remember(db, user.id, "Has an exam on 18 December 2026", embed=False)
    model = FakeClient()
    every_handler = handlers(fake_embedder(worker_pool, model), retention_days=90)

    await schedule_housekeeping(db)
    assert await JobsLoop(worker_pool, every_handler, owner="loop:1").run_due() == 1

    call = model.embed_calls[0]
    assert (call.texts, call.task) == (
        ["Lives in Surat", "Has an exam on 18 December 2026"],
        "document",
    )
    rows = await db.fetch(
        "SELECT memory_id, dimensions FROM memory_embeddings WHERE model = $1 ORDER BY memory_id",
        FAKE_MODEL,
    )
    assert [tuple(row) for row in rows] == [
        (fact, EMBEDDING_DIMENSIONS) for fact in (done, old_model, never)
    ]
    assert await value(db, "SELECT count(*) FROM memory_embeddings") == 4  # the old one stays
    logged = await db.fetch("SELECT purpose, user_id FROM llm_calls")
    assert [tuple(row) for row in logged] == [("embed", None)]

    assert await embed_missing(worker_pool, fake_embedder(worker_pool, model)) == 0
    assert len(model.embed_calls) == 1  # nothing was missing: no second call


async def test_housekeeping_goes_on_when_the_embedding_call_fails(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE_A)
    await remember(db, user.id, "Has a dog named Bruno", embed=False)
    model = FakeClient()
    model.embed_error = BUSY

    await schedule_housekeeping(db)
    assert (
        await JobsLoop(
            worker_pool, handlers(fake_embedder(worker_pool, model), retention_days=90), owner="l:1"
        ).run_due()
        == 1
    )

    assert await value(db, "SELECT count(*) FROM memory_embeddings") == 0
    assert await value(db, "SELECT count(*) FROM jobs WHERE status = 'pending'") == 1  # tomorrow


async def test_a_fact_that_changed_while_it_was_embedded_keeps_no_stale_vector(
    db: asyncpg.Connection,
) -> None:
    user = await active_user(db, PHONE_A)
    fact = await remember(db, user.id, "Lives in Rajkot", "profile", embed=False)
    vector = fake_embedding("Lives in Rajkot")
    await memories.replace(
        db, fact, user_id=user.id, kind="profile", text="Lives in Surat", importance=4
    )

    saved = await memory_embeddings.save(
        db, memory_id=fact, model=FAKE_MODEL, embedding=vector, text="Lives in Rajkot"
    )

    assert saved is False
    assert await value(db, "SELECT count(*) FROM memory_embeddings") == 0
    assert await memory_embeddings.save(
        db, memory_id=fact, model=FAKE_MODEL, embedding=vector, text="Lives in Surat"
    )


async def test_a_failed_embedding_does_not_undo_the_close_and_is_made_up_later(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE_A)
    await incoming(
        worker_pool,
        PHONE_A,
        "maru naam Meera chhe ane hu Rajkot ma rahu chhu",
        sent_ago=timedelta(hours=3),
    )
    model = ClosingModel(
        "The user Meera lives in Rajkot.",
        [{"action": "add", "kind": "profile", "text": "Name is Meera", "importance": 5}],
    )
    model.embed_error = BUSY
    for _ in range(2):  # the reply, then the close of the session that is three hours old
        held = await take_lock(db, user.id)
        await run_turn(turn_deps(worker_pool, SENDER, model), held)
        await conversations.release(db, held)

    session = await sessions.newest(db, user.id)
    assert session is not None and session.closed_at is not None
    assert session.summary == "The user Meera lives in Rajkot." and session.close_error is None
    assert await memories.count(db, user.id) == 1
    assert await value(db, "SELECT count(*) FROM memory_embeddings") == 0

    model.embed_error = None
    assert await embed_missing(worker_pool, fake_embedder(worker_pool, model)) == 1
    assert await value(db, "SELECT count(*) FROM memory_embeddings") == 1
