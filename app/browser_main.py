"""Browser worker process (Phase 8): python -m app.browser_main

Works the queued browser runs, read-only, two at a time (``BROWSER_CONCURRENCY``). It
needs the database and the model key; it never sends WhatsApp messages. It runs in its
own container (``docker compose up -d browser``) or, for debugging, on Windows:

    --headed   show the browser window
"""

import argparse
import asyncio
import contextlib
import signal
import sys
from collections.abc import Sequence

from app.agent.firewall import Firewall
from app.browser.sub_agent import Limits
from app.browser.worker import BrowserWorker, WorkerConfig
from app.core.config import Settings, get_settings
from app.core.logging import get_logger, setup_logging
from app.core.startup_checks import ConfigError
from app.db.migrate import MigrationError, assert_schema_current
from app.db.pool import WORKER_SERVER_SETTINGS, create_pool
from app.integrations.fake_client import FAKE_MODEL
from app.integrations.llm_limiter import LlmLimiter
from app.worker_main import model_client

logger = get_logger("app.browser")

COMMAND_TIMEOUT_S = 10.0


def worker_config(settings: Settings, *, headed: bool = False) -> WorkerConfig:
    fake = settings.LLM_PROVIDER == "fake"
    return WorkerConfig(
        model=FAKE_MODEL if fake else settings.BROWSER_MODEL,
        limits=Limits(
            max_steps=settings.BROWSER_MAX_STEPS,
            max_seconds=float(settings.BROWSER_MAX_SECONDS),
            max_calls=settings.BROWSER_MAX_CALLS,
        ),
        concurrency=settings.BROWSER_CONCURRENCY,
        fixtures={"*": (settings.BROWSER_FIXTURE_HOST, settings.BROWSER_FIXTURE_PORT)}
        if settings.BROWSER_FIXTURES
        else None,
        headed=headed or settings.BROWSER_HEADED,
    )


async def run(stop: asyncio.Event, *, headed: bool = False) -> None:
    settings = get_settings()
    setup_logging(level=settings.LOG_LEVEL, log_dir=settings.LOG_DIR, file_name="browser.log")
    if settings.LLM_PROVIDER != "fake" and not settings.GEMINI_API_KEY:
        raise ConfigError("Cannot start: GEMINI_API_KEY is not set")
    pool = await create_pool(
        settings.DATABASE_URL,
        app_name="wa_agent_browser",
        max_size=settings.BROWSER_CONCURRENCY * 2 + 2,
        command_timeout=COMMAND_TIMEOUT_S,
        server_settings=WORKER_SERVER_SETTINGS,
    )
    try:
        async with pool.acquire() as conn:
            await assert_schema_current(conn)
        fake = settings.LLM_PROVIDER == "fake"
        client = model_client(settings)
        limiter = LlmLimiter(pool, settings.LLM_LIMITS)
        firewall = Firewall(
            client,
            limiter,
            model=FAKE_MODEL if fake else settings.FIREWALL_MODEL,
            fallback_model=None if fake else settings.FIREWALL_FALLBACK_MODEL,
        )
        config = worker_config(settings, headed=headed)
        worker = BrowserWorker(pool, client, limiter, firewall, config)
        logger.info(
            "browser worker ready (model %s, %s at a time)", config.model, config.concurrency
        )
        await worker.serve(stop)
    finally:
        await pool.close()
        logger.info("browser worker stopped")


async def _main(headed: bool) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):  # Windows: Ctrl+C cancels instead
            loop.add_signal_handler(sig, stop.set)
    await run(stop, headed=headed)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m app.browser_main", description=__doc__)
    parser.add_argument("--headed", action="store_true", help="show the browser window")
    args = parser.parse_args(argv)
    try:
        asyncio.run(_main(args.headed))
    except KeyboardInterrupt:
        pass
    except (ConfigError, MigrationError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
