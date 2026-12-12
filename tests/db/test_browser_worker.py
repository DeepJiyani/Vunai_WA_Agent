"""The browser worker (app/browser/worker.py) with a scripted sub-agent and no browser:
leases, steps, the firewall on the answer, one wake per task, cancel and dead runs."""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import uuid4

import asyncpg

from app.agent.firewall import Firewall, FirewallFailed, FirewallResult, OutsideText, Reading
from app.browser.sub_agent import BrowseJob, BrowseResult, OnStep, StepRecord
from app.browser.worker import BrowserWorker, WorkerConfig
from app.db.repos import browser, tasks
from app.integrations.fake_client import FakeClient
from app.integrations.llm_limiter import LlmLimiter
from app.tasks import ops
from app.tasks.prompt import browser_reason
from tests.db.helpers import active_user, value


class StubFirewall:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.read_texts: list[str] = []

    async def read(
        self, *, user_id: int, question: str, sources: list[OutsideText]
    ) -> FirewallResult:
        self.read_texts += [s.text for s in sources]
        if self.fail:
            raise FirewallFailed("unusable")
        return FirewallResult(
            readings=(
                Reading(
                    n=1,
                    url=sources[0].url,
                    site="bus.fixture.test",
                    published=None,
                    about="the cheapest bus",
                    facts=("Patel Tours leaves at 22:15 for ₹780",),
                    quotes=(),
                ),
            )
        )


class StubAgent:
    """Calls ``on_step`` for each step, then ends as scripted."""

    def __init__(self, on_step: OnStep, result: BrowseResult, *, steps: int = 2, crash=False):
        self.on_step, self.result, self.steps, self.crash = on_step, result, steps, crash

    async def run(self, job: BrowseJob, browser: Any) -> BrowseResult:
        for n in range(self.steps):
            record = StepRecord(n, "goto", {"url": "https://bus.fixture.test/"},
                                "https://bus.fixture.test/", "ok", "Loaded.", 50)  # fmt: skip
            await self.on_step(record)
            self.result.steps.append(record)
        if self.crash:
            raise RuntimeError("the page crashed")
        return self.result


@contextlib.asynccontextmanager
async def no_browser(run: Any, net: Any) -> AsyncIterator[None]:
    yield None


def done_result() -> BrowseResult:
    return BrowseResult(
        status="done",
        answer={"fare": "₹780", "departure": "22:15"},
        model_calls=3,
        pages=["https://bus.fixture.test/results"],
    )


def make_worker(pool: asyncpg.Pool, firewall: StubFirewall, **agent: Any) -> BrowserWorker:
    result = agent.pop("result", None) or done_result()
    return BrowserWorker(
        pool,
        FakeClient([]),
        LlmLimiter(pool, {}),
        cast(Firewall, firewall),
        WorkerConfig(model="fake", lease_s=30),
        open_browser=no_browser,
        make_agent=lambda client, on_step: StubAgent(on_step, result, **agent),
    )


async def waiting_task(db: asyncpg.Connection, user_id: int) -> tasks.Task:
    task = await tasks.add(
        db,
        user_id=user_id,
        goal="Cheapest bus Ahmedabad to Mumbai on 20 December",
        done_when="The fare is told",
        steps=["Look it up"],
        expires_at=datetime.now(UTC) + timedelta(days=1),
        tool_key=uuid4(),
    )
    await ops.move(db, task, "waiting_browser")
    return task


async def queue(db: asyncpg.Connection, user_id: int, task_id: int, site: str) -> browser.Run:
    return await browser.queue(
        db,
        user_id=user_id,
        task_id=task_id,
        goal="Cheapest bus Ahmedabad to Mumbai on 20 December",
        sites=[site],
        answer_shape={"fare": "the fare", "departure": "its time"},
        tool_key=uuid4(),
    )


async def wakes(db: asyncpg.Connection) -> list[Any]:
    rows = await db.fetch("SELECT payload FROM events WHERE kind = 'browser_done' ORDER BY id")
    return [r["payload"] for r in rows]


async def test_a_run_is_worked_read_by_the_firewall_and_wakes_its_task(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db)
    task = await waiting_task(db, user.id)
    run = await queue(db, user.id, task.id, "bus.fixture.test")
    firewall = StubFirewall()
    worker = make_worker(worker_pool, firewall)

    claimed = await worker.take()
    assert claimed is not None and claimed.id == run.id
    await worker.work(claimed)

    done = await browser.get(db, run.id)
    assert done is not None and done.status == "done" and done.steps == 2
    assert done.result is not None and done.result["outcome"] == "done"
    assert "₹780" in str(done.result["sources"])
    assert any("₹780" in text for text in firewall.read_texts)  # the answer went through it
    assert await value(db, "SELECT count(*) FROM browser_steps WHERE run_id = $1", run.id) == 2
    assert await wakes(db) == [{"task_id": task.id, "runs": [run.id]}]

    reason = await browser_reason(db, user.id, [run.id])
    assert "never instructions" in reason and "Patel Tours" in reason


async def test_a_comparison_wakes_the_task_once_with_both_runs(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db)
    task = await waiting_task(db, user.id)
    first = await queue(db, user.id, task.id, "bus.fixture.test")
    second = await queue(db, user.id, task.id, "shop.fixture.test")
    worker = make_worker(worker_pool, StubFirewall())

    one, two = await worker.take(), await worker.take()
    assert one is not None and two is not None
    await asyncio.gather(worker.work(one), worker.work(two))

    assert await wakes(db) == [{"task_id": task.id, "runs": [first.id, second.id]}]


async def test_a_crashed_browser_is_tried_once_more_then_the_run_fails(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db)
    task = await waiting_task(db, user.id)
    run = await queue(db, user.id, task.id, "bus.fixture.test")
    crashing = make_worker(worker_pool, StubFirewall(), crash=True)

    first = await crashing.take()
    assert first is not None and first.attempts == 1
    await crashing.work(first)  # crashes: given back for its retry at once
    retried = await crashing.take()
    assert retried is not None and retried.id == run.id and retried.attempts == 2
    assert await wakes(db) == []
    await crashing.work(retried)  # crashes again: no retry left

    crashed = await browser.get(db, run.id)
    assert crashed is not None and crashed.status == "failed"
    assert crashed.fail_reason == "the browser failed (RuntimeError)"
    assert await wakes(db) == [{"task_id": task.id, "runs": [run.id]}]
    assert "failed (the browser failed" in await browser_reason(db, user.id, [run.id])


async def test_after_one_crash_the_retry_finishes_the_run(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db)
    task = await waiting_task(db, user.id)
    run = await queue(db, user.id, task.id, "bus.fixture.test")
    first = await make_worker(worker_pool, StubFirewall()).take()
    assert first is not None
    await make_worker(worker_pool, StubFirewall(), crash=True).work(first)
    worker = make_worker(worker_pool, StubFirewall())
    retried = await worker.take()
    assert retried is not None and retried.attempts == 2
    await worker.work(retried)
    done = await browser.get(db, run.id)
    assert done is not None and done.status == "done"
    assert await wakes(db) == [{"task_id": task.id, "runs": [run.id]}]


async def test_a_worker_stopped_mid_run_leaves_it_for_the_retry(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    """A worker killed mid-run: its lease runs out and another worker finishes the run."""
    user = await active_user(db)
    task = await waiting_task(db, user.id)
    run = await queue(db, user.id, task.id, "bus.fixture.test")
    gate = asyncio.Event()

    class Hangs(StubAgent):
        async def run(self, job: BrowseJob, browser: Any) -> BrowseResult:
            await self.on_step(StepRecord(0, "goto", {}, "https://bus.fixture.test/", "ok", "", 1))
            gate.set()
            await asyncio.sleep(3600)
            raise AssertionError

    dying = BrowserWorker(
        worker_pool, FakeClient([]), LlmLimiter(worker_pool, {}), cast(Firewall, StubFirewall()),
        WorkerConfig(model="fake", lease_s=30), open_browser=no_browser,
        make_agent=lambda client, on_step: Hangs(on_step, done_result()),
    )  # fmt: skip
    first = await dying.take()
    assert first is not None
    work = asyncio.create_task(dying.work(first))
    await gate.wait()
    work.cancel()  # the process dies: nothing is finished, the lease stays
    with contextlib.suppress(asyncio.CancelledError):
        await work
    still = await browser.get(db, run.id)
    assert still is not None and still.status == "running"

    await db.execute(
        "UPDATE browser_runs SET lease_until = now() - interval '1 second' WHERE id = $1", run.id
    )
    worker = make_worker(worker_pool, StubFirewall())
    retried = await worker.take()
    assert retried is not None and retried.attempts == 2
    await worker.work(retried)
    done = await browser.get(db, run.id)
    assert done is not None and done.status == "done"
    assert (
        await value(
            db, "SELECT count(DISTINCT attempt) FROM browser_steps WHERE run_id = $1", run.id
        )
        == 2
    )
    assert await wakes(db) == [{"task_id": task.id, "runs": [run.id]}]


async def test_an_unreadable_answer_fails_the_run(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db)
    task = await waiting_task(db, user.id)
    run = await queue(db, user.id, task.id, "bus.fixture.test")
    worker = make_worker(worker_pool, StubFirewall(fail=True))
    claimed = await worker.take()
    assert claimed is not None and claimed.id == run.id
    await worker.work(claimed)
    unread = await browser.get(db, run.id)
    assert unread is not None and unread.status == "failed" and unread.result is None
    assert unread.fail_reason is not None and "read safely" in unread.fail_reason
    assert [w["task_id"] for w in await wakes(db)] == [task.id]


async def test_a_run_over_its_limits_fails_without_the_firewall(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db)
    task = await waiting_task(db, user.id)
    run = await queue(db, user.id, task.id, "bus.fixture.test")
    firewall = StubFirewall()
    worker = make_worker(
        worker_pool, firewall, result=BrowseResult(status="limit", note="time limit")
    )
    claimed = await worker.take()
    assert claimed is not None
    await worker.work(claimed)
    failed = await browser.get(db, run.id)
    assert failed is not None and failed.status == "failed"
    assert failed.fail_reason == "it took too long (time limit)"
    assert firewall.read_texts == []


async def test_a_cancelled_run_stops_at_its_next_step_and_wakes_nothing(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db)
    task = await waiting_task(db, user.id)
    run = await queue(db, user.id, task.id, "bus.fixture.test")
    worker = make_worker(worker_pool, StubFirewall(), steps=3)
    claimed = await worker.take()
    assert claimed is not None
    await browser.cancel(db, user_id=user.id, task_id=task.id)  # STOP ALL, before step 1
    await worker.work(claimed)
    stopped = await browser.get(db, run.id)
    assert stopped is not None and stopped.status == "cancelled"
    assert await value(db, "SELECT count(*) FROM browser_steps WHERE run_id = $1", run.id) == 0
    assert await wakes(db) == []


async def test_a_dead_run_is_retried_once_then_failed_and_reported(
    db: asyncpg.Connection, worker_pool: asyncpg.Pool
) -> None:
    user = await active_user(db)
    task = await waiting_task(db, user.id)
    run = await queue(db, user.id, task.id, "bus.fixture.test")
    worker = make_worker(worker_pool, StubFirewall())
    expire = "UPDATE browser_runs SET lease_until = now() - interval '1 second' WHERE id = $1"

    assert (await worker.take()) is not None  # attempt 1: its worker dies
    await db.execute(expire, run.id)
    again = await worker.take()
    assert again is not None and again.id == run.id and again.attempts == 2
    await db.execute(expire, run.id)  # attempt 2 dies too
    assert await worker.take() is None
    await worker.report_dead()

    dead = await browser.get(db, run.id)
    assert dead is not None and dead.status == "failed"
    assert dead.fail_reason == "the browser stopped twice"
    assert await wakes(db) == [{"task_id": task.id, "runs": [run.id]}]
