"""STOP, START and "delete my data" in the turn (D14 to D16)."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import asyncpg
import pytest

from app.db.repos import (
    agent_runs,
    approvals,
    browser,
    conversations,
    memories,
    memory_embeddings,
    reminders,
    tasks,
    tool_calls,
    users,
)
from app.integrations.fake_client import FAKE_MODEL, FakeClient, fake_embedding
from app.integrations.whatsapp_client import NotSent
from app.messaging import commands, fallbacks
from app.messaging.privacy import contact_hash
from app.reminders.schedule import Repeat
from app.vault.crypto import MasterKey, new_master_key_text
from app.vault.service import Vault
from app.worker.turn import run_turn
from tests.db.helpers import active_user, take_lock, value
from tests.db.table_convention import ALLOWED_WITHOUT_USER
from tests.support.chat import DATA_HASH_KEY, incoming, turn_deps
from tests.support.fakes import FakeSender

PHONE = "919800000001"


class Chat:
    """One user's chat with the bot: a sender and a model that last the whole test."""

    def __init__(self, db: asyncpg.Connection, pool: asyncpg.Pool, user: users.User) -> None:
        self.db, self.pool, self.user = db, pool, user
        self.sender = FakeSender()
        self.model = FakeClient()

    async def turn(self) -> float:
        held = await take_lock(self.db, self.user.id)
        try:
            return await run_turn(turn_deps(self.pool, self.sender, self.model), held)
        finally:
            await conversations.release(self.db, held)

    async def says(self, text: str, **more: object) -> str:
        """The user writes ``text``; returns what they got back ("" if nothing)."""
        sent_before = len(self.sender.sent)
        await incoming(self.pool, PHONE, text, **more)  # type: ignore[arg-type]
        await self.turn()
        return "\n".join(message.body for message in self.sender.sent[sent_before:])

    async def status(self) -> str | None:
        user = await users.get(self.db, self.user.id)
        return user.status if user else None


@pytest.fixture
async def chat(db: asyncpg.Connection, worker_pool: asyncpg.Pool) -> Chat:
    return Chat(db, worker_pool, await active_user(db, PHONE))


def text(key: fallbacks.FallbackKey, language: users.Language = "en") -> str:
    return fallbacks.fallback_text(key, language)


async def rows(db: asyncpg.Connection, table: str) -> int:
    return await value(db, f"SELECT count(*) FROM {table}")


# --- D14: STOP and START ----------------------------------------------------------------


async def test_stop_gets_the_fixed_text_and_the_user_is_ignored_from_then_on(
    db: asyncpg.Connection, chat: Chat
) -> None:
    assert (await chat.says("kem cho")).startswith("Fake reply")
    calls = len(chat.model.calls)

    assert await chat.says("STOP") == text("stopped")

    assert await chat.status() == "stopped"
    assert len(chat.model.calls) == calls  # no model call
    kinds = await db.fetch("SELECT kind, status FROM outbound_messages ORDER BY id")
    assert [tuple(row) for row in kinds] == [("reply", "sent"), ("notice", "sent")]

    # Later messages leave no rows at all, and nothing goes out for them.
    before = (await rows(db, "messages"), await rows(db, "events"))
    sent, read = len(chat.sender.sent), len(chat.sender.read)
    await incoming(chat.pool, PHONE, "are you there?", expect="ignored")
    await incoming(chat.pool, PHONE, "stop", expect="ignored")
    await chat.turn()
    assert (await rows(db, "messages"), await rows(db, "events")) == before
    assert (len(chat.sender.sent), len(chat.sender.read)) == (sent, read)


async def test_stop_in_gujarati_is_answered_in_gujarati_and_closes_a_send_in_doubt(
    db: asyncpg.Connection, chat: Chat
) -> None:
    await db.execute(
        "INSERT INTO outbound_messages "
        "(user_id, kind, body, status, send_attempt, sending_at, check_after) "
        "VALUES ($1, 'admin', 'a send in doubt', 'sending', 1, now(), now() + interval '1 hour')",
        chat.user.id,
    )

    assert await chat.says("બંધ કરો.") == text("stopped", "gu")

    waiting = await db.fetch("SELECT body, status FROM outbound_messages ORDER BY id")
    assert [tuple(row) for row in waiting] == [
        ("a send in doubt", "unknown"),  # it is not sent again after a STOP
        (text("stopped", "gu"), "sent"),
    ]


async def test_the_stop_text_is_tried_once_and_never_sent_later(
    db: asyncpg.Connection, chat: Chat
) -> None:
    chat.sender = FakeSender(outcomes=[NotSent("network")])

    assert await chat.says("stop") == text("stopped")  # tried, but WhatsApp was not reached
    assert await chat.status() == "stopped"

    await db.execute("UPDATE outbound_messages SET next_attempt_at = now()")
    await chat.turn()  # the worker finds the draft that is due

    assert len(chat.sender.sent) == 1  # no second try
    assert await value(db, "SELECT status FROM outbound_messages") == "failed"


async def test_start_makes_a_stopped_user_active_and_gets_the_fixed_text(
    db: asyncpg.Connection, chat: Chat
) -> None:
    await chat.says("stop")
    calls = len(chat.model.calls)

    assert await chat.says("Start") == text("resumed")

    assert await chat.status() == "active" and len(chat.model.calls) == calls
    assert (await chat.says("kem cho")).startswith("Fake reply")
    # Neither command is part of the conversation the model reads.
    said = " ".join(message.content for message in chat.model.calls[-1].messages)
    assert "stop" not in said.lower() and "start" not in said.lower()


async def test_start_from_an_active_user_is_ordinary_chat(chat: Chat) -> None:
    assert (await chat.says("start")).startswith("Fake reply")
    assert await chat.status() == "active"


async def test_the_session_of_a_stopped_user_is_closed_without_a_model_call(
    db: asyncpg.Connection, chat: Chat
) -> None:
    await chat.says("maru naam Meera chhe ane hu Rajkot ma rahu chhu", sent_ago=timedelta(hours=2))
    await chat.says("stop")
    calls = len(chat.model.calls)
    await db.execute("UPDATE sessions SET close_after = now()")

    await chat.turn()  # the session of two hours ago
    await chat.turn()  # the session that holds only the STOP

    closed = await db.fetch("SELECT close_error, summary FROM sessions")
    assert [tuple(row) for row in closed] == [("user is not served", None)] * 2
    assert len(chat.model.calls) == calls


# --- D15: delete, the whole path ----------------------------------------------------------


async def user_tables(db: asyncpg.Connection) -> list[str]:
    """Every table of the schema that holds users' data, read from the catalogue."""
    found = await db.fetch(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = current_schema() AND c.relkind = 'r' ORDER BY 1"
    )
    return [row["relname"] for row in found if row["relname"] not in ALLOWED_WITHOUT_USER]


async def test_delete_my_data_and_yes_delete_every_row_of_the_user(
    db: asyncpg.Connection, chat: Chat
) -> None:
    user = chat.user
    await chat.says("maru naam Meera chhe", sent_ago=timedelta(minutes=5))
    fact = await memories.add(
        db, user_id=user.id, kind="profile", text="Name is Meera", importance=5
    )
    await memory_embeddings.save(
        db, memory_id=fact.id, model=FAKE_MODEL, embedding=fake_embedding("Name is Meera")
    )
    await db.execute(
        "INSERT INTO jobs (user_id, kind, due_at) "
        "VALUES ($1, 'reminder', now() + interval '1 day')",
        user.id,
    )
    run = await agent_runs.open_run(db, user_id=user.id, session_id=None, event_ids=[], prompt={})
    await tool_calls.add(
        db,
        run.id,
        [
            tool_calls.NewCall(
                step=0, position=0, call_id="call-0", name="list_known", risk="READ",
                idem_key=uuid4(), status="pending", args_redacted={},
            )
        ],
    )  # fmt: skip
    reminder = await reminders.add(
        db,
        user_id=user.id,
        text="Call the doctor",
        timezone="Asia/Kolkata",
        first_local=datetime(2026, 12, 11, 8, 0),
        repeat=Repeat(),
        next_at=datetime.now(UTC) + timedelta(days=1),
    )
    await reminders.add_occurrence(
        db, reminder_id=reminder.id, user_id=user.id, due_at=datetime.now(UTC), outcome="due"
    )
    task = await tasks.add(
        db,
        user_id=user.id,
        goal="Find a hotel in Udaipur",
        done_when="the user picked one",
        steps=["search"],
        expires_at=datetime.now(UTC) + timedelta(days=7),
        tool_key=None,
    )
    await tasks.add_input(
        db,
        user_id=user.id,
        task_id=task.id,
        kind="choice",
        question="Which one?",
        options=["A", "B"],
        expires_at=datetime.now(UTC) + timedelta(days=1),
    )
    await approvals.add(
        db,
        user_id=user.id,
        task_id=task.id,
        run_id=run.id,
        tool="set_reminder",
        args={"text": "x"},
        args_hash=b"h",
        summary="Set a reminder: x",
        key=uuid4(),
    )
    vault = Vault(MasterKey.from_text(new_master_key_text()))
    secret = await vault.store(db, user_id=user.id, kind="site_login", label="x", value=b"pw")
    await vault.read(db, user_id=user.id, item_id=secret.id, tool="test")
    await db.execute(
        "INSERT INTO connected_accounts (user_id, provider, account_label, scopes, status) "
        "VALUES ($1, 'google', 'r***@gmail.com', '{}', 'active')",
        user.id,
    )
    await db.execute(
        "INSERT INTO one_time_links (user_id, purpose, token_hash, expires_at) "
        "VALUES ($1, 'login', 'h', now() + interval '10 minutes')",
        user.id,
    )
    await db.execute(
        "INSERT INTO undo_actions (user_id, call_key, kind, label, data, expires_at) "
        "VALUES ($1, gen_random_uuid(), 'calendar_create', 'Gym', '{}', "
        "now() + interval '30 minutes')",
        user.id,
    )
    browse = await browser.queue(
        db,
        user_id=user.id,
        task_id=task.id,
        goal="Cheapest bus",
        sites=["redbus.in"],
        answer_shape={"fare": "the fare"},
        tool_key=uuid4(),
    )
    await browser.add_step(
        db, run_id=browse.id, attempt=1, step=0, action="goto", args={},
        url="https://redbus.in/", outcome="ok", note="Loaded.", latency_ms=1,
    )  # fmt: skip
    tables = await user_tables(db)
    assert {"browser_runs", "browser_steps"} <= set(tables)
    assert {"user_keys", "vault_items", "vault_reads", "connected_accounts"} <= set(tables)
    assert {"users", "conversations", "messages", "events", "outbound_messages"} <= set(tables)
    assert {"sessions", "memories", "memory_embeddings", "jobs"} <= set(tables)
    assert {"agent_runs", "tool_calls", "reminders", "reminder_occurrences"} <= set(tables)
    assert {"tasks", "task_steps", "approvals", "pending_inputs"} <= set(tables)
    for table in tables:  # the user has a row in every one of them
        assert await rows(db, table) > 0, table
    calls = len(chat.model.calls)

    assert await chat.says("Delete my data") == text("delete_confirm")
    assert await chat.status() == "active" and await rows(db, "memories") == 1  # nothing yet

    assert await chat.says("YES") == text("delete_done")

    assert len(chat.model.calls) == calls  # no model call for either
    assert chat.sender.sent[-1].body == text("delete_done")  # the last text went out first
    for table in tables:  # no row in any table refers to the user: none is left at all
        assert await rows(db, table) == 0, table
    marker = await db.fetchrow("SELECT phone_hash, wa_user_hash FROM deleted_contacts")
    assert marker is not None and marker["phone_hash"] == contact_hash(PHONE, DATA_HASH_KEY)
    assert PHONE not in marker["phone_hash"]
    counters = await db.fetch("SELECT user_id FROM llm_calls")
    assert counters and all(row["user_id"] is None for row in counters)

    # The number is now a stranger: nothing is stored, nothing is sent.
    await incoming(chat.pool, PHONE, "hello?", expect="ignored")
    assert await rows(db, "messages") == 0


# --- D16: delete, the other paths ----------------------------------------------------------


async def test_another_message_cancels_the_request_and_is_answered(
    db: asyncpg.Connection, chat: Chat
) -> None:
    await chat.says("delete my data")

    assert (await chat.says("na na, rehva do")).startswith("Fake reply")

    notes = chat.model.calls[-1].system or ""
    assert commands.NOT_CONFIRMED_NOTE in notes  # the model knows nothing was deleted
    assert await conversations.pending_command(db, chat.user.id) is None
    assert (await chat.says("yes")).startswith("Fake reply")  # a late YES confirms nothing
    assert await chat.status() == "active"
    assert commands.NOT_CONFIRMED_NOTE not in (chat.model.calls[-1].system or "")


async def test_yes_after_ten_minutes_is_ordinary_chat(db: asyncpg.Connection, chat: Chat) -> None:
    await chat.says("delete my data")
    await db.execute(
        "UPDATE conversations SET pending_command_expires_at = now() - interval '1 second'"
    )

    assert (await chat.says("yes")).startswith("Fake reply")
    assert await chat.status() == "active"


async def test_yes_without_a_request_is_ordinary_chat(chat: Chat) -> None:
    assert (await chat.says("yes")).startswith("Fake reply")
    assert await chat.status() == "active"


async def test_yes_with_another_message_next_to_it_does_not_confirm(
    db: asyncpg.Connection, chat: Chat
) -> None:
    await chat.says("delete my data")
    await incoming(chat.pool, PHONE, "yes")

    assert (await chat.says("wait, no")).startswith("Fake reply")  # both in one turn
    assert await chat.status() == "active"
    assert await conversations.pending_command(db, chat.user.id) is None


async def test_the_user_is_deleted_even_if_the_last_text_cannot_be_sent(
    db: asyncpg.Connection, chat: Chat
) -> None:
    await chat.says("delete my data")
    chat.sender = FakeSender(outcomes=[NotSent("network")] * 5)

    await incoming(chat.pool, PHONE, "yes")
    assert await chat.turn() > 0  # the text waits for its next try, and the deletion with it
    assert await chat.status() == "active"

    for _ in range(4):  # its other four tries
        await db.execute(
            "UPDATE outbound_messages SET next_attempt_at = now() WHERE status = 'draft'"
        )
        await chat.turn()

    assert len(chat.sender.sent) == 5
    assert await chat.status() is None and await rows(db, "users") == 0
    assert await rows(db, "deleted_contacts") == 1


async def test_a_crash_after_yes_resumes_and_deletes_once(
    db: asyncpg.Connection, chat: Chat
) -> None:
    await chat.says("delete my data")

    async def crash(_: object) -> None:
        raise RuntimeError("the worker died while sending")

    chat.sender = FakeSender(during_send=crash)
    await incoming(chat.pool, PHONE, "yes")
    with pytest.raises(RuntimeError):
        await chat.turn()
    assert await chat.status() == "active"  # the YES is saved, the deletion not yet done
    assert await value(db, "SELECT count(*) FROM events WHERE kind = 'delete_user'") == 1

    chat.sender = FakeSender()
    await db.execute("UPDATE outbound_messages SET check_after = now() WHERE status = 'sending'")
    await chat.turn()

    assert await chat.status() is None
    assert await rows(db, "deleted_contacts") == 1 and await rows(db, "events") == 0


async def test_stop_while_a_delete_waits_stops_and_deletes_nothing(
    db: asyncpg.Connection, chat: Chat
) -> None:
    await chat.says("delete my data")

    assert await chat.says("stop") == text("stopped")

    assert await chat.status() == "stopped"
    assert await value(db, "SELECT pending_command FROM conversations") is None


# --- the near-command hint in the turn -----------------------------------------------------


async def test_a_wish_to_delete_that_is_no_command_reaches_the_model_with_the_hint(
    chat: Chat,
) -> None:
    assert (await chat.says("please delete all my data")).startswith("Fake reply")
    assert commands.PRIVACY_HINT in (chat.model.calls[-1].system or "")

    await chat.says("kem cho")
    assert commands.PRIVACY_HINT not in (chat.model.calls[-1].system or "")
