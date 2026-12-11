"""The memory tools and ``set_language`` against Postgres (D1 to D4)."""

from datetime import datetime
from typing import Any, cast
from uuid import uuid4
from zoneinfo import ZoneInfo

import asyncpg
import pytest
from pydantic import ValidationError

from app.agent.registry import NoArgs, Registry, Report, ToolContext, ToolRefused
from app.agent.tools import default_registry
from app.agent.tools import memory as memory_tools
from app.agent.tools.language import LanguageArgs, SetLanguage
from app.agent.tools.memory import (
    Forget,
    ForgetArgs,
    ListKnown,
    RecallArgs,
    RecallMemory,
    Remember,
    RememberArgs,
)
from app.db.repos import memories, users
from app.integrations.fake_client import FakeClient, fake_tool_turn
from app.memory.embedder import Embedder, embed_missing
from app.worker import model_call
from app.worker.turn import run_turn
from tests.db.helpers import active_user, take_lock, value
from tests.support.chat import fake_embedder, incoming, turn_deps
from tests.support.fakes import FakeSender

PHONE, OTHER = "919800000003", "919800000004"
IST = ZoneInfo("Asia/Kolkata")


def ctx(pool: asyncpg.Pool, user_id: int) -> ToolContext:
    return ToolContext(
        pool=pool,
        user_id=user_id,
        session_id=None,
        key=uuid4(),
        now=datetime(2026, 12, 14, 9, 0, tzinfo=IST),
        timezone="Asia/Kolkata",
    )


async def remember(
    db: asyncpg.Connection, pool: asyncpg.Pool, user_id: int, text: str, **fields: Any
) -> Any:
    context = ctx(pool, user_id)
    async with db.transaction():
        return context, await Remember().apply(db, context, RememberArgs(text=text, **fields))


async def texts(db: asyncpg.Connection, user_id: int) -> list[str]:
    return [m.text for m in await memories.list_for_user(db, user_id)]


async def test_remember_saves_a_fact_with_the_calls_key(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    context, out = await remember(db, worker_pool, user.id, "  Lives in   Surat ", kind="profile")
    assert out.payload["saved"] is True
    assert out.report == Report("saved", "Lives in Surat")
    assert out.digest_line == f"Saved fact {out.payload['id']}: Lives in Surat"
    row = await db.fetchrow("SELECT kind, text, tool_key FROM memories")
    assert row is not None
    assert (row["kind"], row["text"], row["tool_key"]) == ("profile", "Lives in Surat", context.key)
    assert Remember().redact(RememberArgs(text="Lives in Surat")) == {
        "kind": "fact",
        "importance": 3,
        "chars": 14,
    }


async def test_the_same_fact_is_not_saved_twice(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    await remember(db, worker_pool, user.id, "Lives in Surat")
    _, again = await remember(db, worker_pool, user.id, "lives in surat")
    assert again.payload["already_known"] is True
    assert again.report is None and again.digest_line is None
    assert await texts(db, user.id) == ["Lives in Surat"]


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("Card number is 4111 1111 1111 1111", "long_number"),
        ("I live in Surat", "not_an_english_note"),
        ("સુરતમાં રહે છે", "not_an_english_note"),
    ],
)
async def test_remember_refuses_what_the_extractor_would_drop(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, text: str, code: str
) -> None:
    user = await active_user(db, PHONE)
    with pytest.raises(ToolRefused) as refused:
        await remember(db, worker_pool, user.id, text)
    assert refused.value.code == code
    assert await texts(db, user.id) == []


async def test_a_fact_that_is_too_long_is_refused_by_its_arguments() -> None:
    with pytest.raises(ValidationError):
        Registry.parse(Remember(), {"text": "Likes " + "x" * 300})


async def test_remember_refuses_when_the_memory_is_full(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await active_user(db, PHONE)
    monkeypatch.setattr(memory_tools, "MAX_FACTS_PER_USER", 1)
    await remember(db, worker_pool, user.id, "Lives in Surat")
    with pytest.raises(ToolRefused) as refused:
        await remember(db, worker_pool, user.id, "Likes cricket")
    assert refused.value.code == "memory_full"


async def test_forget_deletes_the_fact_and_its_embedding(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    _, saved = await remember(db, worker_pool, user.id, "Likes cricket")
    await remember(db, worker_pool, user.id, "Lives in Surat")
    await embed_missing(worker_pool, fake_embedder(worker_pool, FakeClient()))
    assert await value(db, "SELECT count(*) FROM memory_embeddings") == 2

    fact_id = saved.payload["id"]
    async with db.transaction():
        out = await Forget().apply(
            db, ctx(worker_pool, user.id), ForgetArgs(ids=[fact_id, fact_id, 999999])
        )
    assert out.payload == {
        "deleted": [{"id": fact_id, "text": "Likes cricket"}],
        "not_found": [999999],
    }
    assert out.report == Report("forgot", "Likes cricket")
    assert out.digest_line is not None and "Likes cricket" in out.digest_line
    assert await texts(db, user.id) == ["Lives in Surat"]
    assert await value(db, "SELECT count(*) FROM memory_embeddings") == 1


async def test_forget_cannot_touch_another_users_facts(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user, other = await active_user(db, PHONE), await active_user(db, OTHER)
    _, theirs = await remember(db, worker_pool, other.id, "Likes cricket")
    with pytest.raises(ToolRefused) as refused:
        async with db.transaction():
            await Forget().apply(
                db, ctx(worker_pool, user.id), ForgetArgs(ids=[theirs.payload["id"]])
            )
    assert refused.value.code == "not_found"
    assert await texts(db, other.id) == ["Likes cricket"]


async def test_set_language_sets_the_column_and_one_preference_fact(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    tool = SetLanguage()
    async with db.transaction():
        out = await tool.apply(db, ctx(worker_pool, user.id), LanguageArgs(language="en"))
    assert out.report == Report("language", "English")
    async with db.transaction():
        await tool.apply(db, ctx(worker_pool, user.id), LanguageArgs(language="gu"))

    found = await users.get(db, user.id)
    assert found is not None and found.language == "gu"
    prefs = await memories.list_for_user(db, user.id, ["preference"])
    assert [(m.text, m.importance) for m in prefs] == [("Wants replies in Gujarati", 5)]


async def test_list_known_and_recall_show_only_this_users_facts(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user, other = await active_user(db, PHONE), await active_user(db, OTHER)
    await remember(db, worker_pool, user.id, "Name is Asha", kind="profile", importance=5)
    await remember(db, worker_pool, user.id, "Daughter Riya studies in Pune")
    await remember(db, worker_pool, other.id, "Daughter Meera studies in Delhi")
    embedder = fake_embedder(worker_pool, FakeClient())
    await embed_missing(worker_pool, embedder)

    listed = await ListKnown().run(ctx(worker_pool, user.id), NoArgs())
    assert [f["text"] for f in listed.payload["facts"]] == [
        "Name is Asha",
        "Daughter Riya studies in Pune",
    ]
    assert listed.payload["total"] == 2
    assert all("id" in f for f in listed.payload["facts"])

    found = await RecallMemory(embedder).run(
        ctx(worker_pool, user.id), RecallArgs(query="daughter studies")
    )
    assert [f["text"] for f in found.payload["facts"]] == ["Daughter Riya studies in Pune"]


async def test_the_users_tools_are_registered() -> None:
    registry = default_registry(cast(Embedder, None))  # kept, never called here
    assert registry.names == [
        "remember",
        "forget",
        "recall_memory",
        "list_known",
        "set_language",
        "current_time",
        "set_reminder",
        "list_reminders",
        "update_reminder",
        "cancel_reminder",
        "snooze_reminder",
        "create_task",
        "update_plan",
        "step_done",
        "skip_step",
        "ask_user",
        "answer_question",
        "follow_up",
        "complete_task",
        "list_tasks",
        "cancel_task",
    ]
    risks = {name: registry.get(name).risk for name in registry.names}  # type: ignore[union-attr]
    assert risks == {
        "remember": "WRITE",
        "forget": "WRITE",
        "recall_memory": "READ",
        "list_known": "READ",
        "set_language": "WRITE",
        "current_time": "READ",
        "set_reminder": "WRITE",
        "list_reminders": "READ",
        "update_reminder": "WRITE",
        "cancel_reminder": "WRITE",
        "snooze_reminder": "WRITE",
        "create_task": "NOTE",
        "update_plan": "NOTE",
        "step_done": "NOTE",
        "skip_step": "NOTE",
        "ask_user": "NOTE",
        "answer_question": "NOTE",
        "follow_up": "NOTE",
        "complete_task": "NOTE",
        "list_tasks": "READ",
        "cancel_task": "WRITE",
    }


async def test_a_fact_saved_in_a_turn_is_embedded_after_the_reply(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(model_call, "RETRY_BASE_DELAY_S", 0.0)
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "remember that I live in Surat")
    model = FakeClient(
        [
            fake_tool_turn(("remember", {"text": "Lives in Surat", "kind": "profile"})),
            "I've saved it!",  # a claim the done remember backs: no second try
        ]
    )
    sender = FakeSender()
    claim = await take_lock(db, user.id)
    await run_turn(turn_deps(worker_pool, sender, model), claim)

    assert [s.body for s in sender.sent] == ["I've saved it!"]
    assert await texts(db, user.id) == ["Lives in Surat"]
    assert await value(db, "SELECT count(*) FROM memory_embeddings") == 1
    assert await value(db, "SELECT status FROM tool_calls") == "done"
    assert await value(db, "SELECT args_redacted->>'chars' FROM tool_calls") == "14"
