"""The browser worker (Phase 8): takes queued browser runs and works them, read-only.

A run is taken with ``FOR UPDATE SKIP LOCKED`` and a lease that a background task keeps
renewing; when the lease cannot be renewed (the run was cancelled, or another worker
took it after ours ran out) the run stops at its next step. A run whose worker died, or whose
browser crashed, is taken again once, with a fresh browser; after that it fails.

Each run gets a fresh browser behind its own network guard, and the sub-agent works the
goal. Its answer, its note and its question come from websites, so they go through the
content firewall; only what the firewall keeps is stored. The task wakes once, when the
last of its runs has finished, with all of them (``browser_done``).

The worker never sends WhatsApp messages: it only writes runs, steps and inbox events.
"""

import asyncio
import contextlib
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

import asyncpg

from app.agent.firewall import Firewall, FirewallFailed, OutsideText
from app.browser.controller import BrowserController
from app.browser.net_filter import NetFilter
from app.browser.sub_agent import (
    BrowseJob,
    BrowserAgent,
    BrowseResult,
    Limits,
    OnStep,
    StepRecord,
)
from app.core.logging import get_logger
from app.db.pool import Connection
from app.db.repos import browser, tasks
from app.db.repos.browser import Run
from app.integrations.base import BaseAIClient
from app.integrations.llm_limiter import LimitedClient, LlmLimiter
from app.tasks import ops

logger = get_logger("browser.worker")

LEASE_S = 60
POLL_S = 2.0

# Sub-agent ends that are an answer to report (with what it found, or why not).
ANSWERED = frozenset({"done", "gave_up", "ask_user"})


class RunLost(Exception):
    """The run is no longer ours: it was cancelled, or another worker took it."""


@dataclass(frozen=True)
class WorkerConfig:
    model: str
    limits: Limits = Limits()
    concurrency: int = 2
    lease_s: int = LEASE_S
    poll_s: float = POLL_S
    fixtures: Mapping[str, tuple[str, int]] | None = None
    headed: bool = False


BrowserFactory = Callable[[Run, NetFilter], Any]  # -> an async context manager


class Agent(Protocol):
    async def run(self, job: BrowseJob, browser: Any) -> BrowseResult: ...


AgentFactory = Callable[[BaseAIClient, OnStep], Agent]


class BrowserWorker:
    def __init__(
        self,
        pool: asyncpg.Pool,
        client: BaseAIClient,
        limiter: LlmLimiter,
        firewall: Firewall,
        config: WorkerConfig,
        *,
        open_browser: BrowserFactory | None = None,
        make_agent: AgentFactory | None = None,
    ) -> None:
        self._pool = pool
        self._client = client
        self._limiter = limiter
        self._firewall = firewall
        self._config = config
        self._open_browser = open_browser or _real_browser(config.headed)
        self._make_agent = make_agent or (
            lambda client, on_step: BrowserAgent(
                client, config.model, limits=config.limits, on_step=on_step
            )
        )
        self._running: set[asyncio.Task[None]] = set()

    async def serve(self, stop: asyncio.Event) -> None:
        """Take runs until ``stop`` is set; then let the open runs finish their step."""
        while not stop.is_set():
            await self.report_dead()
            while len(self._running) < self._config.concurrency:
                run = await self.take()
                if run is None:
                    break
                job = asyncio.create_task(self.work(run), name=f"browser-run-{run.id}")
                self._running.add(job)
                job.add_done_callback(self._running.discard)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=self._config.poll_s)
        for job in list(self._running):
            job.cancel()
        await asyncio.gather(*self._running, return_exceptions=True)

    async def take(self) -> Run | None:
        async with self._pool.acquire() as conn:
            return await browser.claim(conn, lease_seconds=self._config.lease_s)

    async def report_dead(self) -> None:
        """Runs whose worker died on their last attempt: failed, and their task told."""
        async with self._pool.acquire() as conn, conn.transaction():
            for run in await browser.fail_dead(conn):
                logger.warning("Browser run %s failed: its worker stopped twice", run.id)
                await _report(conn, run)

    async def work(self, run: Run) -> None:
        """Work one run to its end; any failure is stored as the run's failure."""
        attempt = run.attempts
        lost = asyncio.Event()
        renewer = asyncio.create_task(self._keep_lease(run, attempt, lost))
        try:
            result = await self._browse(run, attempt, lost)
            status, stored, reason = await self._outcome(run, result)
        except RunLost:
            logger.info("Browser run %s is no longer ours; stopped", run.id)
            return
        except asyncio.CancelledError:
            raise  # the worker is stopping: the lease runs out and the run is retried
        except Exception as exc:  # a crash of the browser or the page
            logger.exception("Browser run %s crashed", run.id)
            async with self._pool.acquire() as conn:
                if await browser.release(conn, run.id, attempt):
                    logger.info("Browser run %s will be tried once more", run.id)
                    return  # taken again with a fresh browser
            status, stored, reason = "failed", None, f"the browser failed ({type(exc).__name__})"
            result = None
        finally:
            renewer.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await renewer
        await self._finish(run, attempt, status, stored, reason, result)

    async def _keep_lease(self, run: Run, attempt: int, lost: asyncio.Event) -> None:
        while True:
            await asyncio.sleep(self._config.lease_s / 3)
            async with self._pool.acquire() as conn:
                mine = await browser.renew(
                    conn, run.id, attempt, lease_seconds=self._config.lease_s
                )
            if not mine:
                lost.set()
                return

    async def _browse(self, run: Run, attempt: int, lost: asyncio.Event) -> BrowseResult:
        async def on_step(step: StepRecord) -> None:
            async with self._pool.acquire() as conn:
                # Each step renews the lease too: a cancel stops the run at its next step.
                if lost.is_set() or not await browser.renew(
                    conn, run.id, attempt, lease_seconds=self._config.lease_s
                ):
                    raise RunLost
                await browser.add_step(
                    conn,
                    run_id=run.id,
                    attempt=attempt,
                    step=step.step,
                    action=step.action,
                    args=step.args,
                    url=step.url,
                    outcome=step.status,
                    note=step.note,
                    latency_ms=step.latency_ms,
                )

        client = LimitedClient(self._client, self._limiter, purpose="browser", user_id=run.user_id)
        agent = self._make_agent(client, on_step)
        job = BrowseJob(goal=run.goal, sites=tuple(run.sites), answer_shape=run.answer_shape)
        net = NetFilter(fixtures=self._config.fixtures)
        started = time.monotonic()
        async with self._open_browser(run, net) as page:
            result = await agent.run(job, page)
        logger.info(
            "Browser run %s ended %s: %s steps, %s calls, %.0f s",
            run.id,
            result.status,
            len(result.steps),
            result.model_calls,
            time.monotonic() - started,
        )
        return result

    async def _outcome(
        self, run: Run, result: BrowseResult
    ) -> tuple[str, dict[str, Any] | None, str | None]:
        """What is stored: the firewall's reading of the answer, or why there is none."""
        if result.status not in ANSWERED:
            return "failed", None, _limit_reason(result)
        try:
            reading = await self._firewall.read(
                user_id=run.user_id, question=run.goal, sources=[_as_outside(run, result)]
            )
        except FirewallFailed as exc:
            logger.warning("Browser run %s: the firewall could not read its answer", run.id)
            return "failed", None, f"the answer could not be read safely ({exc})"
        return "done", {"outcome": result.status, **reading.payload()}, None

    async def _finish(
        self,
        run: Run,
        attempt: int,
        status: str,
        stored: dict[str, Any] | None,
        reason: str | None,
        result: BrowseResult | None,
    ) -> None:
        async with self._pool.acquire() as conn, conn.transaction():
            if run.task_id is not None:  # one finish at a time per task: one wake
                await tasks.get(conn, run.task_id, lock=True)
            closed = await browser.finish(
                conn,
                run.id,
                attempt,
                status="done" if status == "done" else "failed",
                result=stored,
                fail_reason=reason,
                steps=len(result.steps) if result else 0,
                model_calls=result.model_calls if result else 0,
            )
            if closed is not None:
                await _report(conn, closed)


async def _report(conn: Connection, run: Run) -> None:
    """Wake the task once all of its runs have finished, with every unreported result."""
    if run.task_id is None:
        return
    task = await tasks.get(conn, run.task_id, lock=True)
    if task is None or task.finished:
        return
    ids = await browser.take_unreported(conn, task.id)
    if not ids:
        return
    await ops.wake(
        conn,
        task.user_id,
        ops.BROWSER_EVENT,
        task_id=task.id,
        dedupe_key=f"browser:{task.id}:{ids[-1]}",
        payload={"runs": ids},
    )


def _as_outside(run: Run, result: BrowseResult) -> OutsideText:
    """The sub-agent's answer as one source for the firewall: everything it says came
    from the pages it read."""
    parts = [f"Looked up: {run.goal}", f"Ended: {result.status}"]
    if result.answer:
        parts.append("Answer: " + json.dumps(result.answer, ensure_ascii=False))
    if result.note:
        parts.append(f"Note: {result.note}")
    if result.question:
        parts.append(f"Question for the user: {result.question}")
    url = result.pages[-1] if result.pages else f"https://{run.sites[0]}/"
    return OutsideText(
        n=1, url=url, title=f"Browser lookup on {run.sites[0]}", text="\n".join(parts)
    )


def _limit_reason(result: BrowseResult) -> str:
    if result.status == "limit":
        return f"it took too long ({result.note or 'limit reached'})"
    return result.note or "the browser failed"


def _real_browser(headed: bool) -> BrowserFactory:
    def open_browser(run: Run, net: NetFilter) -> BrowserController:
        return BrowserController(run.sites, net=net, headed=headed)

    return open_browser
