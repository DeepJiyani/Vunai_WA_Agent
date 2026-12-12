"""Folds in the turn: a long conversation stays inside the budget (D8, D9)."""

import json
from collections.abc import Sequence
from datetime import timedelta

import asyncpg

from app.bot.context import FIXED_PROMPT_TOKENS, TURN_NOTES_TOKENS
from app.bot.tokens import estimate_tokens
from app.core.exceptions import GeminiIntegrationError
from app.db.repos import conversations, sessions
from app.integrations.base import ChatOptions, SystemPrompt, Turn
from app.integrations.fake_client import FakeCall, FakeClient
from app.memory import summarizer
from app.worker.session_work import MAX_FOLD_FAILURES
from app.worker.turn import run_turn
from tests.db.helpers import active_user, take_lock, value
from tests.support.chat import incoming, turn_deps
from tests.support.fakes import FakeSender

PHONE = "919800000001"
BUDGET = 14500
GUJARATI = "આજે ઓફિસમાં આખો દિવસ મીટિંગ જ ચાલી, માથું દુખે છે અને હજુ ઘણું કામ બાકી છે"
HINDI = "आज ऑफिस में पूरा दिन मीटिंग ही चली, सिर दुख रहा है और अभी बहुत काम बाकी है"


class TalkingModel(FakeClient):
    """Answers every chat with a reply of normal length, and every fold with notes
    that name the fold, so a test can tell the calls apart."""

    def __init__(self) -> None:
        super().__init__()
        self.fold_error: Exception | None = None

    @property
    def chats(self) -> list[FakeCall]:
        return [call for call in self.calls if call.options.json_schema is None]

    @property
    def folds(self) -> list[FakeCall]:
        return [call for call in self.calls if call.options.json_schema is not None]

    async def generate_chat(
        self,
        system: str | SystemPrompt | None,
        messages: Sequence[Turn],
        options: ChatOptions | None = None,
    ):
        if options is not None and options.json_schema is not None:
            if self.fold_error is not None:
                self.queue(self.fold_error)
            else:
                self.queue(json.dumps({"summary": f"Notes after fold {len(self.folds) + 1}."}))
        else:
            self.queue(f"reply {len(self.chats) + 1} {HINDI}")
        return await super().generate_chat(system, messages, options)


async def converse(
    db: asyncpg.Connection,
    pool: asyncpg.Pool,
    user_id: int,
    model: TalkingModel,
    sender: FakeSender,
    numbers: range,
) -> None:
    """The user writes one message per number; each gets its turn and its reply."""
    for number in numbers:
        await incoming(pool, PHONE, f"message {number} {GUJARATI}")
        held = await take_lock(db, user_id)
        await run_turn(turn_deps(pool, sender, model), held)
        await conversations.release(db, held)


def history_tokens(call: FakeCall) -> int:
    return sum(estimate_tokens(message.content) for message in call.messages)


async def test_a_200_message_conversation_stays_inside_the_budget(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    model, sender = TalkingModel(), FakeSender()

    await converse(db, worker_pool, user.id, model, sender, range(1, 101))  # 200 with the replies

    assert len(model.chats) == 100 and len(sender.sent) == 100
    for call in model.chats:
        system = call.system or ""
        memory = (
            system[system.index("WHAT YOU REMEMBER") :] if "WHAT YOU REMEMBER" in system else ""
        )
        used = FIXED_PROMPT_TOKENS + estimate_tokens(memory) + history_tokens(call)
        assert used <= BUDGET

    # Folds happened, each one building on the notes of the one before.
    assert 2 <= len(model.folds) <= 8
    assert "NOTES SO FAR\n(none yet)" in model.folds[0].messages[0].content
    assert "NOTES SO FAR\nNotes after fold 1." in model.folds[1].messages[0].content
    assert "User: message 1 " in model.folds[0].messages[0].content
    session = await sessions.newest(db, user.id)
    assert session is not None and session.fold_failures == 0
    assert session.rolling_summary == f"Notes after fold {len(model.folds)}."
    assert await value(db, "SELECT count(*) FROM sessions") == 1

    # The last call: the notes are in the prompt, and the newest messages are raw.
    last = model.chats[-1]
    assert "Earlier in this conversation: Notes after fold" in (last.system or "")
    assert last.messages[-1].content == f"message 100 {GUJARATI}"
    assert last.messages[-2].content == f"reply 99 {HINDI}"
    assert "message 1 " not in " ".join(m.content for m in last.messages)
    # No message is in two places: what the notes cover is not sent raw again.
    folded_through = session.folded_through_id
    assert folded_through is not None
    oldest_raw = await value(
        db, "SELECT id FROM messages WHERE text = $1", last.messages[0].content.split("\n")[0]
    )
    assert oldest_raw > folded_through
    # Every fold call is logged as memory work for this user.
    purposes = await db.fetch(
        "SELECT purpose, count(*) AS n FROM llm_calls WHERE user_id = $1 GROUP BY 1", user.id
    )
    assert {r["purpose"]: r["n"] for r in purposes} == {"chat": 100, "memory": len(model.folds)}


async def test_a_failed_fold_costs_only_history_and_three_failures_stop_the_folding(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    model, sender = TalkingModel(), FakeSender()
    model.fold_error = GeminiIntegrationError("busy", status_code=503)

    await converse(db, worker_pool, user.id, model, sender, range(1, 61))

    assert len(sender.sent) == 60  # every message got its reply
    assert all(sent.body.startswith("reply ") for sent in sender.sent)
    assert len(model.folds) == MAX_FOLD_FAILURES  # then the session is no longer folded
    session = await sessions.newest(db, user.id)
    assert session is not None
    assert session.fold_failures == MAX_FOLD_FAILURES and session.rolling_summary is None
    last = model.chats[-1]
    assert FIXED_PROMPT_TOKENS + TURN_NOTES_TOKENS + history_tokens(last) <= BUDGET
    assert last.messages[-1].content == f"message 60 {GUJARATI}"
    assert "WHAT YOU REMEMBER" not in (last.system or "")
    failed = await value(
        db, "SELECT count(*) FROM llm_calls WHERE purpose = 'memory' AND status = 'failed'"
    )
    assert failed == MAX_FOLD_FAILURES


async def test_a_fold_that_works_again_clears_the_failures(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    model, sender = TalkingModel(), FakeSender()
    await incoming(worker_pool, PHONE, "sharuaat", sent_ago=timedelta(minutes=5))
    await converse(db, worker_pool, user.id, model, sender, range(1, 2))
    session = await sessions.newest(db, user.id)
    assert session is not None
    await sessions.count_fold_failure(db, session.id)
    await sessions.count_fold_failure(db, session.id)

    await converse(db, worker_pool, user.id, model, sender, range(2, 70))

    after = await sessions.get(db, session.id)
    assert after is not None and after.fold_failures == 0 and after.rolling_summary is not None
    assert summarizer.FOLD_PROMPT == model.folds[0].system
