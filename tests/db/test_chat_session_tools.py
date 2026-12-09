"""ChatSession with tools: the terminal chat and the language evals use the agent loop."""

from datetime import datetime
from zoneinfo import ZoneInfo

import asyncpg

from app.agent.tools import default_registry
from app.bot.chat_session import ChatSession, SessionTools
from app.bot.prompt_loader import load_prompt
from app.db.repos import memories, users
from app.integrations.base import ChatMessage
from app.integrations.fake_client import FAKE_MODEL, FakeClient, fake_tool_turn
from tests.support.chat import fake_embedder

NOW = datetime(2026, 12, 14, 9, 5, tzinfo=ZoneInfo("Asia/Kolkata"))


async def session_with_tools(
    db: asyncpg.Connection, pool: asyncpg.Pool, model: FakeClient
) -> tuple[ChatSession, int]:
    user = await users.invite(db, phone="919800000005")
    tools = SessionTools(default_registry(fake_embedder(pool, model)), pool, user.id)
    session = ChatSession(model, load_prompt("gemini", FAKE_MODEL), lambda: NOW, tools=tools)
    return session, user.id


async def test_a_session_with_tools_runs_them_and_keeps_only_the_reply(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    model = FakeClient(
        [fake_tool_turn(("remember", {"text": "Lives in Surat", "kind": "profile"})), "Noted."]
    )
    session, user_id = await session_with_tools(db, worker_pool, model)

    reply = await session.send("remember that I live in Surat")

    assert reply.text == "Noted."
    assert session.last_calls == ["remember: done"]
    assert [m.text for m in await memories.list_for_user(db, user_id)] == ["Lives in Surat"]
    assert session.history == [
        ChatMessage("user", "remember that I live in Surat"),
        ChatMessage("assistant", "Noted."),
    ]
    assert [s.name for s in model.calls[0].options.tools or ()][:2] == ["remember", "forget"]


async def test_plain_chat_in_a_session_with_tools_is_one_call(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    model = FakeClient(["Majama!"])
    session, _ = await session_with_tools(db, worker_pool, model)
    reply = await session.send("kem cho")
    assert reply.text == "Majama!" and session.last_calls == []
    assert len(model.calls) == 1
