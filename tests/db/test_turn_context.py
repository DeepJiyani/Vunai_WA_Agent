"""What a turn sends to the model: history by session, inside the budget (D7, part of D6)."""

from datetime import timedelta

import asyncpg

from app.bot.context import FIXED_PROMPT_TOKENS, TURN_NOTES_TOKENS
from app.bot.tokens import estimate_tokens
from app.db.repos import conversations, sessions
from app.integrations.fake_client import FakeCall, FakeClient
from app.worker.turn import run_turn
from tests.db.helpers import active_user, take_lock, value
from tests.support.chat import incoming, turn_deps
from tests.support.fakes import FakeSender

PHONE = "919800000001"
SENDER = FakeSender()  # one for the whole file: its message IDs never repeat
GUJARATI = "આજે ઓફિસમાં આખો દિવસ મીટિંગ જ ચાલી, માથું દુખે છે અને હજુ ઘણું કામ બાકી છે"


async def turn(db: asyncpg.Connection, pool: asyncpg.Pool, user_id: int, reply: str) -> FakeCall:
    """Answer what waits with ``reply``; returns what the model was sent."""
    model = FakeClient([reply])
    held = await take_lock(db, user_id)
    await run_turn(turn_deps(pool, SENDER, model), held)
    await conversations.release(db, held)
    chats = [call for call in model.calls if call.options.json_schema is None]
    assert len(chats) == 1  # a long session may add a fold call after the reply
    return chats[0]


def said(call: FakeCall) -> str:
    return " | ".join(message.content for message in call.messages)


async def test_a_closed_session_is_in_the_prompt_as_its_summary_only(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "kal mari exam chhe", sent_ago=timedelta(hours=3))
    await turn(db, worker_pool, user.id, "Best of luck!")
    morning = await sessions.newest(db, user.id)
    assert morning is not None
    await sessions.close(db, morning.id, summary="Has an exam tomorrow and is nervous.")

    await incoming(worker_pool, PHONE, "pachi shu karvu")
    call = await turn(db, worker_pool, user.id, "Aaram kar.")

    assert said(call) == "pachi shu karvu"  # none of the old raw messages
    system = call.system or ""
    assert "Previous conversation, 3 hours ago: Has an exam tomorrow and is nervous." in system
    assert system.index("WHAT YOU REMEMBER") < system.rindex("THIS TURN")  # the block itself
    assert "About them:" not in system and "Earlier in this conversation" not in system


async def test_until_a_session_is_closed_its_messages_stay_in_the_history(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "kal mari exam chhe", sent_ago=timedelta(hours=3))
    await turn(db, worker_pool, user.id, "Best of luck!")

    await incoming(worker_pool, PHONE, "pachi shu karvu")
    call = await turn(db, worker_pool, user.id, "Aaram kar.")

    assert said(call) == "kal mari exam chhe | Best of luck! | pachi shu karvu"
    assert "WHAT YOU REMEMBER" not in (call.system or "")  # nothing is summarised yet
    assert await value(db, "SELECT count(*) FROM sessions") == 2


async def test_folded_messages_are_in_the_prompt_as_the_rolling_summary(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "Diu javu chhe", sent_ago=timedelta(minutes=20))
    await turn(db, worker_pool, user.id, "Kyare?")
    await incoming(worker_pool, PHONE, "december ma", sent_ago=timedelta(minutes=10))
    await turn(db, worker_pool, user.id, "Saras.")
    session = await sessions.newest(db, user.id)
    assert session is not None
    folded_through = await value(db, "SELECT id FROM messages WHERE text = 'Kyare?'")
    await sessions.save_fold(
        db,
        session.id,
        rolling_summary="Wants to go to Diu.",
        folded_through_id=folded_through,
    )

    await incoming(worker_pool, PHONE, "hotel kai saari")
    call = await turn(db, worker_pool, user.id, "Jou chhu.")

    assert said(call) == "december ma | Saras. | hotel kai saari"
    assert "Earlier in this conversation: Wants to go to Diu." in (call.system or "")


async def test_a_long_session_is_cut_to_the_budget_and_keeps_the_newest_messages(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "sharuaat", sent_ago=timedelta(minutes=30))
    await turn(db, worker_pool, user.id, "Hello")
    session = await sessions.newest(db, user.id)
    assert session is not None
    for number in range(150):  # 300 more messages in the same session
        await db.execute(
            "INSERT INTO messages (user_id, role, type, text, sent_at, session_id) "
            "VALUES ($1, 'user', 'text', $2, now() - interval '20 minutes', $3)",
            user.id,
            f"user {number} {GUJARATI}",
            session.id,
        )
        reply_id = await value(
            db,
            "INSERT INTO messages (user_id, role, type, text, session_id) "
            "VALUES ($1, 'assistant', 'text', $2, $3) RETURNING id",
            user.id,
            f"bot {number} {GUJARATI}",
            session.id,
        )
        await db.execute(
            "INSERT INTO outbound_messages (user_id, message_id, kind, body, status) "
            "VALUES ($1, $2, 'reply', 'x', 'sent')",
            user.id,
            reply_id,
        )

    await incoming(worker_pool, PHONE, "chhello savaal")
    call = await turn(db, worker_pool, user.id, "Jawab")

    history = sum(estimate_tokens(message.content) for message in call.messages)
    assert FIXED_PROMPT_TOKENS + TURN_NOTES_TOKENS + history <= 15000
    assert history > 2000  # the budget is used, not wasted
    assert call.messages[-1].content == "chhello savaal"
    assert call.messages[-2].content.startswith("bot 149 ")
    assert call.messages[0].role == "user" and "sharuaat" not in said(call)
