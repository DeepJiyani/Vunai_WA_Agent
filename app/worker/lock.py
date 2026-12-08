"""Keeps the locks this worker holds: one task renews all of them in one statement."""

import asyncio
from collections.abc import Callable, Sequence

import asyncpg

from app.core.logging import get_logger
from app.db.repos import conversations
from app.db.repos.conversations import Claim

logger = get_logger("worker.lock")

RENEWALS_PER_LEASE = 4  # a 60-second lease is renewed every 15 seconds


async def keep_locks(
    pool: asyncpg.Pool,
    held: Callable[[], Sequence[Claim]],
    on_lost: Callable[[Claim], None],
    *,
    interval: float,
) -> None:
    """Renew every held claim each ``interval`` seconds; report the ones that are gone.

    A failed renewal is only logged: the turn's own fenced transactions decide whether
    it may still write, and they extend the lease too.
    """
    while True:
        await asyncio.sleep(interval)
        claims = list(held())
        if not claims:
            continue
        try:
            async with pool.acquire() as conn:
                alive = await conversations.renew(conn, claims)
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError) as exc:
            logger.warning("Could not renew %s locks: %s", len(claims), type(exc).__name__)
            continue
        for claim in claims:
            if claim.user_id not in alive:
                on_lost(claim)
