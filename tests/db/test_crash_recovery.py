"""Crashes and restarts with the worker as a real, separate process (C1, C2) and the
whole path from a signed webhook to a delivered reply.

The worker talks HTTP to a stand-in Meta server, so "exactly one reply" is counted
where it matters: in what Meta was sent.
"""

import json
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import asyncpg
import pytest
from httpx import AsyncClient

from app.core.crash_points import CRASH_POINTS, REMINDER_POINTS, REPLY_POINTS
from app.db.repos import conversations, heartbeats, reminders, users
from app.messaging.inbound import save_status
from app.messaging.parse import OutboundRef, StatusUpdate
from app.reminders.firing import schedule_occurrence
from app.reminders.schedule import Repeat, to_local
from app.scheduler.handlers import schedule_housekeeping
from app.worker.turn import run_turn
from scripts import _webhooks as wh
from tests.db.conftest import search_path
from tests.db.helpers import active_user, row, take_lock, value
from tests.support.chat import incoming, turn_deps
from tests.support.fake_meta import FakeMeta
from tests.support.fakes import ClosingModel, FakeSender
from tests.support.worker_process import WorkerProcess

PHONE = "919800000001"
WEBHOOK_URL = "/api/v1/whatsapp/webhook"
APP_SECRET = "test_app_secret_abc123"  # mock_settings.WHATSAPP_APP_SECRET


@pytest.fixture
def meta() -> Generator[FakeMeta]:
    with FakeMeta() as server:
        yield server


@pytest.fixture
def worker(
    db: asyncpg.Connection, test_dsn: str, schema_name: str, meta: FakeMeta, tmp_path: Path
) -> WorkerProcess:
    return WorkerProcess(
        f"{test_dsn}?search_path={search_path(schema_name)}", meta.base_url, tmp_path / "worker.log"
    )


async def count(db: asyncpg.Connection, sql: str, *args: object) -> int:
    return await value(db, f"SELECT count(*) FROM {sql}", *args)


async def answered(db: asyncpg.Connection) -> bool:
    """Every message handled and every reply out."""
    return (
        await count(db, "events WHERE processed_at IS NULL") == 0
        and await count(db, "outbound_messages") > 0
        and await count(db, "outbound_messages WHERE status NOT IN ('sent', 'delivered')") == 0
    )


async def while_down(
    point: str, db: asyncpg.Connection, pool: asyncpg.Pool, meta: FakeMeta
) -> None:
    """What happens outside the worker while it is down after dying at ``point``."""
    assert len(meta.messages) == (1 if point == "after_accept" else 0)
    if point == "after_accept":
        # Meta has the message; its status update arrives while the worker is down.
        sent = meta.messages[0]
        status = StatusUpdate(
            wa_message_id=sent["id"],
            status="sent",
            timestamp=datetime.now(UTC),
            ref=OutboundRef.decode(sent["biz_opaque_callback_data"]),
        )
        assert await save_status(pool, status) == "sent"
    if point == "after_sending":
        # Nothing reached Meta. The grace period passes without a status update,
        # although the API was up the whole time to receive one.
        await heartbeats.beat(db, "api", datetime.now(UTC) - timedelta(hours=1))
        await db.execute("UPDATE outbound_messages SET check_after = now()")


async def one_reply_sent(
    point: str, db: asyncpg.Connection, meta: FakeMeta, worker: WorkerProcess
) -> None:
    assert len(meta.texts) == 1, worker.output()
    assert meta.texts[0]["to"] == PHONE
    reply = await row(db, "SELECT status, send_attempt, kind FROM outbound_messages")
    assert await count(db, "outbound_messages") == 1
    assert reply["status"] == "sent" and reply["kind"] == "reply"
    assert reply["send_attempt"] == (2 if point == "after_sending" else 1)


@pytest.mark.parametrize("point", REPLY_POINTS)
async def test_a_crash_at_any_point_still_gives_exactly_one_reply(
    point: str,
    db: asyncpg.Connection,
    worker_pool: asyncpg.Pool,
    worker: WorkerProcess,
    meta: FakeMeta,
) -> None:
    await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "kem cho")

    await worker.crash_at(point)
    await while_down(point, db, worker_pool, meta)
    await worker.run_until(lambda: answered(db), then_seconds=2)

    await one_reply_sent(point, db, meta, worker)
    # Only a crash after the model answered and before the reply was saved costs a
    # second model call.
    assert await count(db, "llm_calls") == (2 if point == "after_llm" else 1)
    assert await value(db, "SELECT status FROM agent_runs") == "done"


REMEMBER_SCRIPT = [
    {"calls": [{"name": "remember", "args": {"text": "Lives in Surat", "kind": "profile"}}]},
    {"text": "Noted, you live in Surat."},
]


# Every point a tool run passes (the reminder points belong to a reminder's job).
TOOL_RUN_POINTS = [p for p in CRASH_POINTS if p not in ("in_reminder_fire", "after_job")]


@pytest.mark.parametrize("point", TOOL_RUN_POINTS)
async def test_a_crash_anywhere_in_a_tool_run_saves_the_fact_once_and_replies_once(
    point: str,
    db: asyncpg.Connection,
    worker_pool: asyncpg.Pool,
    worker: WorkerProcess,
    meta: FakeMeta,
    tmp_path: Path,
) -> None:
    """C1 for Phase 3: the real worker dies at each point of a scripted run."""
    script = tmp_path / "script.json"
    script.write_text(json.dumps(REMEMBER_SCRIPT), encoding="utf-8")
    worker.script = script
    user = await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "remember that I live in Surat")

    await worker.crash_at(point)
    await while_down(point, db, worker_pool, meta)
    await worker.run_until(lambda: answered(db), then_seconds=2)

    await one_reply_sent(point, db, meta, worker)
    assert meta.texts[0]["text"]["body"] == "Noted, you live in Surat."
    facts = await db.fetch("SELECT text FROM memories WHERE user_id = $1", user.id)
    assert [f["text"] for f in facts] == ["Lives in Surat"]
    calls = await db.fetch("SELECT name, status FROM tool_calls")
    assert [tuple(c) for c in calls] == [("remember", "done")]
    run = await row(db, "SELECT status, digest FROM agent_runs")
    assert run["status"] == "done" and run["digest"].endswith("Lives in Surat")
    assert await count(db, "agent_runs") == 1


async def test_messages_saved_while_no_worker_ran_are_all_answered(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, worker: WorkerProcess, meta: FakeMeta
) -> None:
    phones = [PHONE, "919800000002"]
    for phone in phones:
        await active_user(db, phone)
        await incoming(worker_pool, phone, "are you there?", sent_ago=timedelta(minutes=40))
        await incoming(worker_pool, phone, "hello??", sent_ago=timedelta(minutes=30))

    await worker.run_until(lambda: answered(db), then_seconds=1)

    assert sorted(text["to"] for text in meta.texts) == phones  # one reply each
    assert await count(db, "llm_calls WHERE status = 'ok'") == 2


async def test_a_new_worker_process_remembers_what_was_learned_before_it_started(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool, worker: WorkerProcess, meta: FakeMeta
) -> None:
    """C1: what the bot remembers is in the database, not in a worker's memory."""
    user = await active_user(db, PHONE)
    learned = ClosingModel(
        "The user મીરા lives in Rajkot.",
        [
            {"action": "add", "kind": "profile", "text": "Name is મીરા", "importance": 5},
            {"action": "add", "kind": "fact", "text": "Lives in Rajkot", "importance": 4},
        ],
    )
    # Told three hours ago and answered; then the session is closed. All of this
    # happens here, in a process the new worker never shares anything with.
    await incoming(
        worker_pool,
        PHONE,
        "maru naam મીરા chhe, hu Rajkot ma rahu chhu",
        sent_ago=timedelta(hours=3),
    )
    await db.execute("UPDATE conversations SET last_user_message_at = now() - interval '3 hours'")
    for _ in range(2):  # the reply, then the close of the session
        held = await take_lock(db, user.id)
        await run_turn(turn_deps(worker_pool, FakeSender(), learned), held)
        await conversations.release(db, held)
    assert await count(db, "sessions WHERE closed_at IS NOT NULL") == 1
    assert await count(db, "memories") == 2

    await incoming(worker_pool, PHONE, "hu kya rahu chhu?")
    await worker.run_until(lambda: answered(db))

    assert len(meta.texts) == 1, worker.output()
    reply = meta.texts[0]["text"]["body"]
    # The stand-in model lists the notes it was given.
    assert reply.startswith("Fake reply 1 to: hu kya rahu chhu?")
    assert "Name is મીરા" in reply and "Lives in Rajkot" in reply, reply
    assert await count(db, "sessions") == 2  # the question started a new session


async def test_from_a_signed_webhook_to_a_delivered_reply(
    db: asyncpg.Connection, db_client: AsyncClient, worker: WorkerProcess, meta: FakeMeta
) -> None:
    async def post(body: dict) -> dict:
        raw = wh.encode(body)
        response = await db_client.post(
            WEBHOOK_URL, content=raw, headers=wh.signed_headers(raw, APP_SECRET)
        )
        assert response.status_code == 200, response.text
        return response.json()["data"]

    user = await users.invite(db, phone=PHONE)
    message = wh.message_item(text="kem cho", phone=PHONE)
    assert (await post(wh.messages_body(message)))["saved"] == 1

    await worker.run_until(lambda: answered(db))

    assert len(meta.texts) == 1, worker.output()
    sent = meta.texts[0]
    assert sent["to"] == PHONE and sent["text"]["body"].startswith("Fake reply 1 to: kem cho")
    assert [mark["message_id"] for mark in meta.read_marks] == [message["id"]]
    assert meta.read_marks[0]["typing_indicator"] == {"type": "text"}

    delivered = wh.status_item(
        message_id=sent["id"], status="delivered", phone=PHONE, ref=sent["biz_opaque_callback_data"]
    )
    assert (await post(wh.statuses_body(delivered)))["statuses"] == 1

    reply = await row(db, "SELECT status, wa_message_id, message_id FROM outbound_messages")
    assert reply["status"] == "delivered" and reply["wa_message_id"] == sent["id"]
    history = await db.fetch(
        "SELECT role, text FROM messages WHERE user_id = $1 ORDER BY id", user.id
    )
    assert [tuple(m) for m in history] == [("user", "kem cho"), ("assistant", sent["text"]["body"])]
    assert await value(db, "SELECT status FROM users WHERE id = $1", user.id) == "active"


@pytest.mark.parametrize("point", REMINDER_POINTS)
async def test_a_crash_anywhere_in_firing_sends_the_reminder_once(
    point: str,
    db: asyncpg.Connection,
    worker_pool: asyncpg.Pool,
    worker: WorkerProcess,
    meta: FakeMeta,
) -> None:
    """C1 for Phase 4: the real worker dies at each point between a reminder's job and
    Meta; after a restart the reminder reaches Meta exactly once."""
    user = await active_user(db, PHONE)
    # The worker would run housekeeping first; park it for tomorrow so the first job it
    # completes is the reminder's.
    await schedule_housekeeping(db, in_seconds=86400)
    now = await value(db, "SELECT now()")
    due = (now + timedelta(seconds=2)).replace(microsecond=0)
    reminder = await reminders.add(
        db, user_id=user.id, text="Take the medicine", timezone="Asia/Kolkata",
        first_local=to_local(due, "Asia/Kolkata"), repeat=Repeat(), next_at=due,
    )  # fmt: skip
    await schedule_occurrence(db, reminder, due)

    await worker.crash_at(point)
    await while_down(point, db, worker_pool, meta)
    if point == "in_reminder_fire":
        # The dead worker's job keeps its 2-minute lease; let that time pass.
        await db.execute("UPDATE jobs SET locked_until = now() WHERE status = 'running'")
    await worker.run_until(lambda: answered(db), then_seconds=2)

    assert len(meta.messages) == 1, worker.output()
    sent = meta.messages[0]
    assert sent["to"] == PHONE and sent["type"] == "interactive"
    assert sent["interactive"]["body"]["text"] == "Reminder: Take the medicine"
    assert await count(db, "reminder_occurrences") == 1
    reply = await row(db, "SELECT status, send_attempt, kind FROM outbound_messages")
    assert reply["status"] == "sent" and reply["kind"] == "reminder"
    assert reply["send_attempt"] == (2 if point == "after_sending" else 1)
    assert await count(db, "llm_calls") == 0  # code's work only
