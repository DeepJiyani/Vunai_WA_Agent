"""Keeps a long-running loop alive: an unexpected error is logged and the loop restarts."""

import asyncio
from collections.abc import Awaitable, Callable

from app.core.logging import get_logger

logger = get_logger("worker.supervisor")

RESTART_DELAY_S = 2.0


async def supervise(
    name: str, run: Callable[[], Awaitable[None]], *, restart_delay: float = RESTART_DELAY_S
) -> None:
    """Run ``run`` until it returns; if it raises, start it again after a short wait."""
    while True:
        try:
            await run()
            return
        except Exception:
            logger.exception("The %s stopped with an error; restarting", name)
            await asyncio.sleep(restart_delay)
