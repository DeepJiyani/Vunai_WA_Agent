"""Worker process: python -m app.worker_main

Runs the chat worker (answers messages) and the jobs loop (timed work) until it is
stopped. Only one worker runs per PC. It starts only when its configuration is
complete and the database schema is current.

    --crash-at <point>   development only: die at that point, to test recovery
"""

import argparse
import asyncio
import contextlib
import os
import signal
import socket
import sys
from collections.abc import Sequence
from datetime import timedelta

import asyncpg
import httpx

from app.agent.firewall import Firewall
from app.agent.loop import Limits
from app.agent.tools import default_registry
from app.agent.tools.browse import Browse
from app.agent.tools.calendar import CalendarAccess
from app.agent.tools.gmail import MailAccess
from app.agent.tools.vault import VaultAccess
from app.agent.tools.web import WebAccess
from app.bot.prompt_loader import load_prompt
from app.core import crash_points
from app.core.config import Settings, get_settings
from app.core.logging import get_logger, setup_logging
from app.core.startup_checks import ConfigError, check_worker_config
from app.db.migrate import MigrationError, assert_schema_current
from app.db.pool import WORKER_SERVER_SETTINGS, create_pool
from app.db.repos.events import INBOX_CHANNEL
from app.integrations.base import BaseAIClient
from app.integrations.fake_client import FAKE_MODEL, FakeClient, load_script
from app.integrations.http import new_http_client
from app.integrations.llm_limiter import LlmLimiter
from app.integrations.whatsapp_client import WhatsAppClient
from app.memory.embedder import Embedder
from app.reminders.firing import FiringRules
from app.scheduler.handlers import handlers, schedule_housekeeping
from app.scheduler.jobs_loop import JobsLoop
from app.vault.google import GoogleAccess
from app.vault.service import Vault, vault_problems
from app.web.fetch import PageFetcher
from app.web.search import TavilySearch
from app.worker.chat_worker import ChatWorker, WorkerConfig
from app.worker.supervisor import supervise
from app.worker.turn import TurnDeps, WhatsApp, run_turn
from app.worker.wakeup import AnotherWorkerRunning, Listener

logger = get_logger("app.worker")

SPARE_CONNECTIONS = 4  # besides one per turn: claims, lock renewal, limiter, jobs
COMMAND_TIMEOUT_S = 10.0


def model_client(settings: Settings) -> BaseAIClient:
    """The chat model. Only its SDK is loaded, which keeps a restart quick."""
    if settings.LLM_PROVIDER == "fake":
        script = load_script(settings.FAKE_LLM_SCRIPT) if settings.FAKE_LLM_SCRIPT else []
        return FakeClient(script=script)
    from app.integrations.gemini_client import GeminiClient

    return GeminiClient(settings)


def turn_deps(
    settings: Settings,
    pool: asyncpg.Pool,
    whatsapp: WhatsApp,
    http: httpx.AsyncClient | None = None,
) -> TurnDeps:
    """What every turn uses. The fake model is counted under its own name, never the real one's."""
    fake = settings.LLM_PROVIDER == "fake"
    model = FAKE_MODEL if fake else settings.AGENT_MODEL
    client = model_client(settings)
    limiter = LlmLimiter(pool, settings.LLM_LIMITS)
    vault = Vault.from_settings(settings)
    google = (
        GoogleAccess(http, settings, vault)
        if vault is not None and http is not None and settings.GOOGLE_CLIENT_ID
        else None
    )
    firewall = Firewall(
        client,
        limiter,
        model=FAKE_MODEL if fake else settings.FIREWALL_MODEL,
        fallback_model=None if fake else settings.FIREWALL_FALLBACK_MODEL,
    )
    embedder = Embedder(
        client=client,
        limiter=limiter,
        model=FAKE_MODEL if fake else settings.EMBEDDING_MODEL,
        dimensions=settings.EMBEDDING_DIMENSIONS,
    )
    return TurnDeps(
        pool=pool,
        whatsapp=whatsapp,
        model=client,
        limiter=limiter,
        bundle=load_prompt("gemini", model=model),
        context_token_budget=settings.CONTEXT_TOKEN_BUDGET,
        utility_model=FAKE_MODEL if fake else settings.UTILITY_MODEL,
        embedder=embedder,
        data_hash_key=settings.DATA_HASH_KEY,
        session_gap=timedelta(minutes=settings.SESSION_GAP_MINUTES),
        late_reply_minutes=settings.LATE_REPLY_MINUTES,
        doubt_grace_seconds=settings.SEND_DOUBT_GRACE_SECONDS,
        registry=default_registry(
            embedder,
            web_access(settings, http, firewall),
            calendar=CalendarAccess(google, settings.UNDO_MINUTES) if google else None,
            mail=MailAccess(google, firewall) if google else None,
            vault=VaultAccess(
                settings.PUBLIC_BASE_URL, settings.LINK_TTL_MINUTES, settings.LINKS_PER_DAY, google
            )
            if vault is not None and settings.PUBLIC_BASE_URL
            else None,
            browse=Browse(settings.BROWSER_RUNS_PER_DAY) if settings.BROWSER_ENABLED else None,
        ),
        agent_limits=Limits(
            max_model_calls=settings.AGENT_MAX_MODEL_CALLS,
            max_work_s=settings.AGENT_MAX_WORK_SECONDS,
        ),
        update_template=settings.UPDATE_TEMPLATE,
        vault=vault,
        google=google,
    )


def web_access(
    settings: Settings, http: httpx.AsyncClient | None, firewall: Firewall
) -> WebAccess | None:
    """The web tools' shared parts; None (no web tools) without a search key."""
    if not settings.TAVILY_API_KEY or http is None:
        return None
    return WebAccess(
        search=TavilySearch(
            http, api_key=settings.TAVILY_API_KEY, base_url=settings.TAVILY_BASE_URL
        ),
        fetcher=PageFetcher(
            http,
            timeout_s=settings.WEB_FETCH_TIMEOUT_S,
            max_bytes=settings.WEB_PAGE_MAX_BYTES,
            max_chars=settings.WEB_TEXT_MAX_CHARS,
        ),
        firewall=firewall,
        hash_key=settings.DATA_HASH_KEY,
        monthly_limit=settings.SEARCH_MONTHLY_LIMIT,
        user_daily_limit=settings.WEB_USER_DAILY_LIMIT,
    )


async def run(stop: asyncio.Event, *, host: str | None = None) -> None:
    settings = get_settings()
    setup_logging(level=settings.LOG_LEVEL, log_dir=settings.LOG_DIR, file_name="worker.log")
    check_worker_config(settings)

    pool = await create_pool(
        settings.DATABASE_URL,
        app_name="wa_agent_worker",
        max_size=settings.WORKER_CONCURRENCY + SPARE_CONNECTIONS,
        command_timeout=COMMAND_TIMEOUT_S,
        server_settings=WORKER_SERVER_SETTINGS,
    )
    http = new_http_client()
    try:
        async with pool.acquire() as conn:
            await assert_schema_current(conn)
            problems = await vault_problems(conn, Vault.from_settings(settings))
        if problems:
            raise ConfigError("Cannot start:\n- " + "\n- ".join(problems))
        whatsapp = WhatsAppClient(settings, http)
        await _serve(settings, pool, whatsapp, http, stop, host or socket.gethostname())
    finally:
        await http.aclose()
        await pool.close()
        logger.info("worker stopped")


async def _serve(
    settings: Settings,
    pool: asyncpg.Pool,
    whatsapp: WhatsAppClient,
    http: httpx.AsyncClient,
    stop: asyncio.Event,
    host: str,
) -> None:
    wake = asyncio.Event()
    listener = Listener(settings.DATABASE_URL, channel=INBOX_CHANNEL, host=host, wake=wake)
    tasks = [asyncio.create_task(listener.run(), name="listener")]
    try:
        # The listener takes this PC's worker lock; nothing else starts before it has it.
        ready = asyncio.create_task(listener.ready.wait())
        await asyncio.wait([ready, tasks[0]], return_when=asyncio.FIRST_COMPLETED)
        ready.cancel()
        if tasks[0].done():
            tasks[0].result()  # raises AnotherWorkerRunning

        deps = turn_deps(settings, pool, whatsapp, http)
        worker = ChatWorker(
            pool,
            WorkerConfig(
                host=host,
                concurrency=settings.WORKER_CONCURRENCY,
                lease_seconds=settings.LOCK_TTL_SECONDS,
                quiet_seconds=settings.CHAT_QUIET_SECONDS,
                max_wait_seconds=settings.CHAT_MAX_WAIT_SECONDS,
            ),
            lambda claim: run_turn(deps, claim),
            wake,
            on_resume=listener.restart,
        )
        every_handler = handlers(
            deps.embedder,
            retention_days=settings.MESSAGE_RETENTION_DAYS,
            firing=FiringRules(
                late_limit=timedelta(hours=settings.REMINDER_LATE_HOURS),
                silence=timedelta(days=settings.REMINDER_SILENCE_DAYS),
                answer_time=timedelta(hours=settings.REMINDER_ANSWER_HOURS),
                check_template=settings.REMINDER_CHECK_TEMPLATE,
            ),
            stopped_keep_days=settings.REMINDER_STOPPED_KEEP_DAYS,
        )
        jobs_loop = JobsLoop(pool, every_handler, owner=f"{host}:{os.getpid()}")
        async with pool.acquire() as conn:
            await schedule_housekeeping(conn)

        loops = [
            asyncio.create_task(supervise("chat worker", lambda: worker.run(stop)), name="chat"),
            asyncio.create_task(supervise("jobs loop", lambda: jobs_loop.run(stop)), name="jobs"),
        ]
        tasks += loops
        logger.info(
            "worker ready (model %s%s)",
            deps.bundle.settings.model,
            ", dry run: nothing is sent to WhatsApp" if settings.WHATSAPP_DRY_RUN else "",
        )
        # The loops return once ``stop`` is set; the listener only ends with an error.
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        if tasks[0].done():
            tasks[0].result()
        await asyncio.gather(*loops)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _install_stop_handlers(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        # Windows has no loop signal handlers: Ctrl+C arrives as KeyboardInterrupt,
        # which cancels the tasks, and they give their locks back on the way out.
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)


async def _main() -> None:
    stop = asyncio.Event()
    _install_stop_handlers(stop)
    await run(stop)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.worker_main", description=__doc__)
    parser.add_argument("--crash-at", choices=crash_points.CRASH_POINTS, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.crash_at:
        if get_settings().ENVIRONMENT != "development":
            sys.exit("--crash-at is for development only (ENVIRONMENT=development)")
        crash_points.arm(args.crash_at)

    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass
    except (ConfigError, MigrationError, AnotherWorkerRunning) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
