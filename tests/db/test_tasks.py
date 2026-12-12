"""Tasks and approvals in the worker's turn, against Postgres (Phase 6).

The model is the fake one: each test scripts its tool calls. A stand-in web search
marks a run as having read outside content, and a test-only IRREVERSIBLE tool counts
how often it ran.
"""

import dataclasses
from datetime import UTC, datetime, timedelta
from typing import Any

import asyncpg
import pytest
from pydantic import BaseModel

from app.agent.registry import NoArgs, Registry, Tool, ToolContext, ToolOutput
from app.agent.tools import default_registry
from app.db.repos import tasks
from app.db.repos.jobs import Job
from app.integrations.fake_client import FakeClient, fake_tool_turn
from app.tasks import ops, otp
from app.tasks.jobs import approval_expire_job, task_wake_job
from app.vault.crypto import MasterKey, new_master_key_text
from app.vault.service import Vault
from app.worker import model_call
from app.worker.turn import run_turn
from tests.db.helpers import active_user, row, take_lock, value
from tests.support.chat import incoming, turn_deps
from tests.support.fakes import FakeSender

PHONE = "919800000061"
SOON = (datetime.now(UTC) + timedelta(days=30)).strftime("%Y-%m-%d")  # a valid reminder day
OTHER = "919800000062"


@pytest.fixture(autouse=True)
def no_wait_between_model_attempts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(model_call, "RETRY_BASE_DELAY_S", 0.0)


class FakeSearch(Tool[NoArgs]):
    """Reads "the web": the run is tainted after it."""

    name = "web_search"
    description = "Search the web."
    args = NoArgs
    risk = "READ"
    untrusted_output = True

    async def run(self, ctx: ToolContext, args: NoArgs) -> ToolOutput:
        return ToolOutput(payload={"sources": [{"url": "https://example.com/match"}]})


class PayArgs(BaseModel):
    to: str


class Pay(Tool[PayArgs]):
    """A test-only IRREVERSIBLE tool: counts its runs."""

    name = "pay"
    description = "Pay someone."
    args = PayArgs
    risk = "IRREVERSIBLE"
    runs: list[str] = []

    async def run(self, ctx: ToolContext, args: PayArgs) -> ToolOutput:
        Pay.runs.append(args.to)
        return ToolOutput(payload={"paid": args.to})

    def summary(self, args: PayArgs, timezone: str) -> str:
        return f"Pay {args.to}"


class Rig:
    def __init__(self, db: asyncpg.Connection, pool: asyncpg.Pool) -> None:
        self.db, self.pool = db, pool
        self.sender = FakeSender()
        self.model = FakeClient()
        deps = turn_deps(pool, self.sender, self.model)
        registry = Registry([*default_registry(deps.embedder).tools, FakeSearch(), Pay()])
        self.deps = dataclasses.replace(deps, registry=registry, update_template="update_v3")
        Pay.runs = []

    async def says(self, text: str | None, **kwargs: Any) -> str:
        return await incoming(self.pool, PHONE, text, **kwargs)

    async def press(self, button: str) -> None:
        await incoming(self.pool, PHONE, "x", type="interactive", details={"reply_id": button})

    async def turn(self, user_id: int) -> float:
        claim = await take_lock(self.db, user_id)
        return await run_turn(self.deps, claim)

    async def run_job(self, kind: str) -> None:
        """Run the pending job of this kind at once, as the jobs loop would."""
        row = await self.db.fetchrow(
            "SELECT id, user_id, kind, payload, attempts, max_attempts FROM jobs "
            "WHERE kind = $1 AND status = 'pending' ORDER BY id LIMIT 1",
            kind,
        )
        assert row is not None, f"no pending {kind} job"
        job = Job(**dict(row))
        handler = {ops.WAKE_JOB: task_wake_job, ops.APPROVAL_EXPIRE_JOB: approval_expire_job}
        finish = await handler[kind](self.pool, job)
        async with self.pool.acquire() as conn, conn.transaction():
            await finish(conn)
            await conn.execute("UPDATE jobs SET status = 'done' WHERE id = $1", job.id)

    def bodies(self) -> list[str]:
        return [m.body for m in self.sender.sent]


CREATE = (
    "create_task",
    {"goal": "Tell the user when gold is below 12000", "done_when": "a source shows it",
     "steps": ["check the price", "tell the user"]},
)  # fmt: skip


async def test_a_task_is_created_and_wakes_for_its_follow_up(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    rig.model.queue(
        fake_tool_turn(CREATE),
        fake_tool_turn(("follow_up", {"task": 1, "after_minutes": 60, "note": "check again"})),
        "I will check the gold price and tell you.",
    )
    await rig.says("gold 12000 thi niche aave to kahe je")
    await rig.turn(user.id)

    task_id = await value(db, "SELECT id FROM tasks")
    if task_id != 1:  # the ID the script used; a fresh schema starts at 1
        pytest.skip("task IDs do not start at 1 in this schema")
    assert await value(db, "SELECT status FROM tasks") == "waiting_time"
    assert await value(db, "SELECT count(*) FROM jobs WHERE kind = 'task_wake'") == 1
    assert await value(db, "SELECT count(*) FROM jobs WHERE kind = 'task_expire'") == 1

    await rig.run_job(ops.WAKE_JOB)
    rig.model.queue(
        fake_tool_turn(("step_done", {"task": 1, "n": 1, "evidence": "11,950 on example.com"})),
        fake_tool_turn(("step_done", {"task": 1, "n": 2, "evidence": "told"})),
        fake_tool_turn(
            (
                "complete_task",
                {
                    "task": 1,
                    "reached": True,
                    "result": "Gold is 11,950",
                    "evidence": ["example.com"],
                },
            )
        ),
        "Gold is now below 12000.",
    )
    await rig.turn(user.id)

    assert await value(db, "SELECT status FROM tasks") == "done"
    assert rig.bodies()[-1] == "Gold is now below 12000."
    assert await value(db, "SELECT task_id FROM agent_runs ORDER BY id DESC LIMIT 1") == 1
    wake = rig.model.calls[-1]
    assert "woke one of your tasks" in str(wake)
    assert await value(db, "SELECT count(*) FROM events WHERE processed_at IS NULL") == 0


async def test_completion_without_evidence_is_refused(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    rig.model.queue(
        fake_tool_turn(CREATE),
        fake_tool_turn(
            ("complete_task", {"task": 1, "reached": True, "result": "done", "evidence": []})
        ),
        "Working on it.",
    )
    await rig.says("gold no bhav check karje")
    await rig.turn(user.id)
    assert await value(db, "SELECT status FROM tasks") == "active"
    refused = await value(db, "SELECT error_code FROM tool_calls WHERE name = 'complete_task'")
    assert refused == "no_evidence"


async def test_a_goal_not_reached_ends_failed_never_done(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    rig.model.queue(
        fake_tool_turn(CREATE),
        fake_tool_turn(
            (
                "complete_task",
                {"task": 1, "reached": False, "result": "It won't drop", "evidence": []},
            )
        ),
        "It won't drop that low.",
    )
    await rig.says("gold no bhav check karje")
    await rig.turn(user.id)
    row = await db.fetchrow("SELECT status, fail_reason FROM tasks")
    assert row is not None
    assert (row["status"], row["fail_reason"]) == ("failed", "goal not reached")


async def test_a_question_waits_and_a_press_wakes_the_task(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    rig.model.queue(
        fake_tool_turn(CREATE),
        fake_tool_turn(
            ("ask_user", {"task": 1, "question": "Which city?", "options": ["Surat", "Rajkot"]})
        ),
        "Let me know the city.",
    )
    await rig.says("gold no bhav check karje")
    await rig.turn(user.id)

    question = rig.sender.sent[-1]
    assert question.body == "Which city?"
    assert [b.id for b in question.buttons] == ["ask:1:0", "ask:1:1"]
    assert await value(db, "SELECT status FROM tasks") == "waiting_user"

    await rig.press("ask:1:1")
    await rig.turn(user.id)  # the press: answered by code, the task wakes
    assert await value(db, "SELECT answer FROM pending_inputs") == "Rajkot"
    assert await value(db, "SELECT type FROM messages WHERE type <> 'text' LIMIT 1") == "command"

    rig.model.queue("Checking Rajkot now.")
    await rig.turn(user.id)  # the task's own run
    assert 'answered "Which city?": Rajkot' in str(rig.model.calls[-1])
    assert rig.bodies()[-1] == "Checking Rajkot now."

    await rig.press("ask:1:0")  # the question was answered already
    await rig.turn(user.id)
    assert rig.bodies()[-1] == "This is no longer active."


async def test_a_quoted_reply_answers_the_question(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    rig.model.queue(
        fake_tool_turn(CREATE),
        fake_tool_turn(("ask_user", {"task": 1, "question": "Your budget per night?"})),
        "Tell me your budget.",
    )
    await rig.says("hotel shodhi aap")
    await rig.turn(user.id)
    asked = await value(
        db, "SELECT o.wa_message_id FROM pending_inputs p JOIN outbound_messages o "
        "ON o.id = p.outbound_id"
    )  # fmt: skip
    await rig.says("5000 rupiya", reply_to=asked)
    await rig.turn(user.id)
    assert await value(db, "SELECT answer FROM pending_inputs") == "5000 rupiya"
    assert await value(db, "SELECT status FROM tasks") == "active"


async def test_a_code_is_never_stored_and_a_late_one_is_hidden(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    rig.model.queue(
        fake_tool_turn(CREATE),
        fake_tool_turn(("ask_user", {"task": 1, "question": "Send the code", "kind": "code"})),
        "Please send the code you get.",
    )
    await rig.says("login kari aap")
    await rig.turn(user.id)

    vault = Vault(MasterKey.from_text(new_master_key_text()))
    await incoming(worker_pool, PHONE, "482913", vault=vault)
    assert await value(db, "SELECT count(*) FROM messages WHERE text LIKE '%482913%'") == 0
    assert await value(db, "SELECT text FROM messages ORDER BY id DESC LIMIT 1") == "[otp]"
    assert await value(db, "SELECT answer FROM pending_inputs") == "[otp]"  # never the code
    assert b"482913" not in await value(db, "SELECT sealed FROM vault_items")
    input_id = await value(db, "SELECT id FROM pending_inputs")
    code = await otp.read_code(db, vault, user_id=user.id, input_id=input_id, tool="t", run_id=None)
    assert code == "482913"  # sealed in the vault, readable by tool code only

    await rig.turn(user.id)  # the [otp] message: hidden, nothing to say
    rig.model.queue("Thanks, got it.")
    await rig.turn(user.id)  # the task's run: told only that the code came
    assert "482913" not in str(rig.model.calls[-1])
    assert await value(db, "SELECT answer FROM pending_inputs") is None  # forgotten
    assert await value(db, "SELECT count(*) FROM vault_items") == 0

    await rig.says("111222")  # after the wait ended
    assert await value(db, "SELECT count(*) FROM messages WHERE text LIKE '%111222%'") == 0
    await rig.turn(user.id)
    assert rig.bodies()[-1].startswith("That code came too late")


async def test_a_write_after_web_content_waits_for_approval_and_runs_once(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    remind = {
        "text": "India match", "at": f"{SOON} 19:00", "heard": "7 vage",
    }  # fmt: skip
    rig.model.queue(
        fake_tool_turn(("web_search", {})),
        fake_tool_turn(("set_reminder", remind)),
        "The match is at 7 PM; please approve the reminder.",
    )
    await rig.says("match kyare che? 7 vage yaad apavje")
    await rig.turn(user.id)

    assert await value(db, "SELECT count(*) FROM reminders") == 0
    approval = await row(db, "SELECT id, status, summary FROM approvals")
    assert approval["status"] == "waiting"
    assert approval["summary"].startswith("Set a reminder: India match, ")
    assert approval["summary"].endswith("19:00 (once)")
    message = rig.sender.sent[-1]
    assert [b.id for b in message.buttons] == [
        f"apv:{approval['id']}:ok",
        f"apv:{approval['id']}:no",
    ]

    await rig.press(f"apv:{approval['id']}:ok")
    await rig.press(f"apv:{approval['id']}:ok")  # a double tap
    await rig.turn(user.id)
    await rig.turn(user.id)
    assert await value(db, "SELECT count(*) FROM reminders") == 1
    assert await value(db, "SELECT status FROM approvals") == "done"
    assert rig.bodies()[-2].startswith("Done: Set a reminder: India match")
    assert rig.bodies()[-1] == "This is no longer active."


async def test_cancel_runs_nothing_and_a_typed_yes_counts_only_after_the_approval(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    rig.model.queue(fake_tool_turn(("pay", {"to": "Ravi"})), "Please approve the payment.")
    await rig.says("Ravi ne pay kar")
    await rig.turn(user.id)
    first = await value(db, "SELECT id FROM approvals")
    await rig.press(f"apv:{first}:no")
    await rig.turn(user.id)
    assert await value(db, "SELECT status FROM approvals") == "cancelled"
    assert Pay.runs == []

    rig.model.queue(fake_tool_turn(("pay", {"to": "Ravi"})), "Please approve the payment.")
    await rig.says("Ravi ne pay kar")
    await rig.turn(user.id)
    await rig.says("ha")  # the approval is the bot's last message
    await rig.turn(user.id)
    assert Pay.runs == ["Ravi"]  # the outside call ran once
    assert await value(db, "SELECT status FROM approvals ORDER BY id DESC LIMIT 1") == "done"


async def test_another_users_approval_is_refused(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    other = await active_user(db, OTHER)
    rig = Rig(db, worker_pool)
    rig.model.queue(fake_tool_turn(("pay", {"to": "Ravi"})), "Please approve.")
    await rig.says("pay Ravi")
    await rig.turn(user.id)
    approval = await value(db, "SELECT id FROM approvals")
    await incoming(
        worker_pool, OTHER, "x", type="interactive", details={"reply_id": f"apv:{approval}:ok"}
    )
    await rig.turn(other.id)
    assert await value(db, "SELECT status FROM approvals") == "waiting"
    assert Pay.runs == []


async def test_an_approval_expires_and_a_late_press_does_nothing(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    rig.model.queue(fake_tool_turn(("pay", {"to": "Ravi"})), "Please approve.")
    await rig.says("pay Ravi")
    await rig.turn(user.id)
    approval = await value(db, "SELECT id FROM approvals")
    await db.execute(
        "UPDATE approvals SET delivered_at = now() - interval '16 minutes' WHERE id = $1", approval
    )
    await rig.run_job(ops.APPROVAL_EXPIRE_JOB)
    assert await value(db, "SELECT status FROM approvals") == "expired"
    await rig.press(f"apv:{approval}:ok")
    await rig.turn(user.id)
    assert Pay.runs == []
    assert rig.bodies()[-1] == "This is no longer active."


async def test_expiry_counts_from_delivery(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    rig.model.queue(fake_tool_turn(("pay", {"to": "Ravi"})), "Please approve.")
    await rig.says("pay Ravi")
    await rig.turn(user.id)
    await db.execute("UPDATE approvals SET delivered_at = now() - interval '5 minutes'")
    await rig.run_job(ops.APPROVAL_EXPIRE_JOB)  # too early: checked again later
    assert await value(db, "SELECT status FROM approvals") == "waiting"
    assert await value(db, "SELECT count(*) FROM jobs WHERE kind = 'approval_expire' "
                           "AND status = 'pending'") == 1  # fmt: skip


async def test_stop_all_cancels_tasks_and_keeps_reminders(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    rig.model.queue(
        fake_tool_turn(CREATE),
        fake_tool_turn(("follow_up", {"task": 1, "after_minutes": 60, "note": "again"})),
        fake_tool_turn(
            (
                "set_reminder",
                {"text": "Pills", "at": f"{SOON} 08:00", "heard": f"{SOON} savare 8 vage"},
            )
        ),
        "Okay.",
    )
    await rig.says(f"gold check karje ane {SOON} savare 8 vage pills yaad apavje")
    await rig.turn(user.id)
    await rig.says("STOP ALL")
    await rig.turn(user.id)

    assert await value(db, "SELECT status FROM tasks") == "cancelled"
    assert await value(db, "SELECT status FROM reminders") == "active"
    assert await value(db, "SELECT count(*) FROM jobs WHERE kind = 'task_wake'") == 0
    assert rig.bodies()[-1] == "Stopped 1 task(s). Reminders are not affected."
    assert await value(db, "SELECT status FROM users WHERE id = $1", user.id) == "active"


async def test_the_budget_ends_a_task_with_a_fixed_text(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    rig.model.queue(
        fake_tool_turn(CREATE),
        fake_tool_turn(("follow_up", {"task": 1, "after_minutes": 60, "note": "again"})),
        "Okay.",
    )
    await rig.says("gold check karje")
    await rig.turn(user.id)
    await db.execute("UPDATE agent_runs SET task_id = 1, model_calls = 40")
    await rig.run_job(ops.WAKE_JOB)
    calls = len(rig.model.calls)
    await rig.turn(user.id)
    assert len(rig.model.calls) == calls  # no model call
    assert await value(db, "SELECT status FROM tasks") == "failed"
    assert rig.bodies()[-1].startswith(
        'The task "Tell the user when gold is below 12000" was stopped'
    )


async def test_progress_goes_out_at_most_every_ten_minutes(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    rig.model.queue(fake_tool_turn(CREATE), "Started.")
    await rig.says("gold check karje")
    await rig.turn(user.id)
    for n in range(2):
        async with worker_pool.acquire() as conn, conn.transaction():
            await ops.wake(conn, user.id, ops.WAKE_EVENT, task_id=1, dedupe_key=f"t:{n}")
        rig.model.queue("Still checking.")
        await rig.turn(user.id)
    assert rig.bodies().count("Still checking.") == 1


async def test_a_users_message_goes_before_a_waiting_task_run(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    rig.model.queue(fake_tool_turn(CREATE), "Started.")
    await rig.says("gold check karje")
    await rig.turn(user.id)
    async with worker_pool.acquire() as conn, conn.transaction():
        await ops.wake(conn, user.id, ops.WAKE_EVENT, task_id=1, dedupe_key="w1")
    await rig.says("kem cho?")
    rig.model.queue("Majama!", "Checked again.")
    await rig.turn(user.id)
    assert rig.bodies()[-1] == "Majama!"
    await rig.turn(user.id)
    assert rig.bodies()[-1] == "Checked again."


async def test_a_task_result_outside_the_window_is_held_with_one_update_template(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    rig.model.queue(
        fake_tool_turn(CREATE),
        fake_tool_turn(("follow_up", {"task": 1, "after_minutes": 60, "note": "again"})),
        "Okay.",
    )
    await rig.says("gold check karje")
    await rig.turn(user.id)
    await db.execute("UPDATE conversations SET last_user_message_at = now() - interval '2 days'")
    await rig.run_job(ops.WAKE_JOB)
    rig.model.queue(
        fake_tool_turn(("step_done", {"task": 1, "n": 1, "evidence": "11,950 example.com"})),
        fake_tool_turn(("skip_step", {"task": 1, "n": 2, "why": "told in the result"})),
        fake_tool_turn(
            (
                "complete_task",
                {"task": 1, "reached": True, "result": "11,950", "evidence": ["example.com"]},
            )
        ),
        "Gold is below 12000 now.",
    )
    await rig.turn(user.id)
    statuses = await db.fetch("SELECT kind, status, content FROM outbound_messages ORDER BY id")
    assert statuses[-2]["status"] == "held"
    template = statuses[-1]["content"]["template"]
    assert template["name"] == "update_v3"
    assert len(template["params"]) == 1 and template["params"][0]  # it names the request
    assert rig.sender.sent[-1].template is not None


async def test_a_simple_question_creates_no_task(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    rig.model.queue("It is 10 AM.")
    await rig.says("ketla vagya?")
    await rig.turn(user.id)
    assert await value(db, "SELECT count(*) FROM tasks") == 0
    assert await tasks.open_for_user(db, user.id) == []


async def test_an_approved_call_cut_off_by_a_crash_never_runs_again(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    """The worker died after marking the call running (committed), before it ended."""
    user = await active_user(db, PHONE)
    rig = Rig(db, worker_pool)
    rig.model.queue(fake_tool_turn(("pay", {"to": "Ravi"})), "Please approve.")
    await rig.says("pay Ravi")
    await rig.turn(user.id)
    approval = await value(db, "SELECT id FROM approvals")
    await db.execute(
        "UPDATE approvals SET status = 'running', created_at = now() - interval '2 hours'"
    )
    await rig.press(f"apv:{approval}:ok")  # pressed again after the restart
    await rig.turn(user.id)
    assert Pay.runs == []
    assert rig.bodies()[-1] == "This is no longer active."
    await rig.run_job(ops.APPROVAL_EXPIRE_JOB)
    assert await value(db, "SELECT status FROM approvals") == "failed"
    assert await value(db, "SELECT result->>'error' FROM approvals") == "unknown"
