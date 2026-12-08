"""Worker process: python -m app.worker_main

Phase 0 has no chat work yet. The worker starts, checks its configuration and
the database schema, says "worker ready", and then checks the database once a
minute. It exists now so that auto-start after a reboot can be proven; the chat
worker and the jobs loop join it in Phase 1.
"""

import asyncio
import contextlib
import signal
import sys

from app.core.config import get_settings
from app.core.logging import get_logger, setup_logging
from app.core.startup_checks import ConfigError, check_startup_config
from app.db.migrate import MigrationError, assert_schema_current
from app.db.pool import create_pool

logger = get_logger("app.worker")

HEARTBEAT_SECONDS = 60


async def run(stop: asyncio.Event) -> None:
    settings = get_settings()
    setup_logging(level=settings.LOG_LEVEL, log_dir=settings.LOG_DIR, file_name="worker.log")
    check_startup_config(settings)

    pool = await create_pool(settings.DATABASE_URL, app_name="wa_agent_worker", max_size=2)
    try:
        async with pool.acquire() as conn:
            await assert_schema_current(conn)
        logger.info("worker ready")

        while not stop.is_set():
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=HEARTBEAT_SECONDS)
            if stop.is_set():
                break
            try:
                await pool.fetchval("SELECT 1")
            except Exception as exc:  # keep running; the pool reconnects on its own
                logger.error("Database check failed: %s", exc)
    finally:
        await pool.close()
        logger.info("worker stopped")


def _install_stop_handlers(stop: asyncio.Event) -> None:
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows: Ctrl+C arrives as KeyboardInterrupt
            pass


async def _main() -> None:
    stop = asyncio.Event()
    _install_stop_handlers(stop)
    await run(stop)


def main() -> None:
    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass
    except (ConfigError, MigrationError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
