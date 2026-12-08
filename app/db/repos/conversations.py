"""The ``conversations`` table: one row per user, holding the user's lock.

The lock is a lease (``lock_expires_at``) plus a fencing token (``lock_token``),
raised on every claim. Only database time is used. Every write a worker makes for a
user starts with :func:`fence`, which fails once the worker's token is stale.
"""

import contextlib
from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass
from datetime import datetime

import asyncpg

from app.db.pool import Connection


@dataclass(frozen=True)
class Claim:
    """A worker's hold on one user: the fencing token it got, and its lease."""

    user_id: int
    token: int
    lease_seconds: int


@dataclass(frozen=True)
class Fenced:
    """What a fenced transaction may need to know about the conversation."""

    last_user_message_at: datetime | None
    now: datetime  # database time


class LockLost(Exception):
    """Another worker claimed this user since our claim: stop, and write nothing."""

    def __init__(self, claim: Claim) -> None:
        super().__init__(f"lock on user {claim.user_id} lost (token {claim.token})")
        self.claim = claim


async def note_user_message(conn: Connection, user_id: int, sent_at: datetime) -> None:
    """Remember the time of the user's latest message (the 24-hour window)."""
    await conn.execute(
        """
        UPDATE conversations
        SET last_user_message_at = GREATEST(last_user_message_at, $2), updated_at = now()
        WHERE user_id = $1
        """,
        user_id,
        sent_at,
    )


async def pending_command(conn: Connection, user_id: int) -> str | None:
    """The command that waits for the user's confirmation, unless its time is over."""
    return await conn.fetchval(
        """
        SELECT pending_command FROM conversations
        WHERE user_id = $1 AND pending_command_expires_at > now()
        """,
        user_id,
    )


async def set_pending_command(
    conn: Connection, user_id: int, command: str, *, minutes: int
) -> None:
    """``command`` now waits for the user's confirmation, for ``minutes``."""
    await conn.execute(
        """
        UPDATE conversations
        SET pending_command = $2,
            pending_command_expires_at = now() + make_interval(mins => $3)
        WHERE user_id = $1
        """,
        user_id,
        command,
        minutes,
    )


async def clear_pending_command(conn: Connection, user_id: int) -> None:
    """Nothing waits for a confirmation any more (it was given, or the user moved on)."""
    await conn.execute(
        """
        UPDATE conversations
        SET pending_command = NULL, pending_command_expires_at = NULL
        WHERE user_id = $1 AND pending_command IS NOT NULL
        """,
        user_id,
    )


async def claim_next(
    conn: Connection,
    *,
    owner: str,
    lease_seconds: int,
    quiet_seconds: float,
    max_wait_seconds: float,
    close_quiet_seconds: float,
) -> Claim | None:
    """Claim one user who has work and whose lock is free; None if there is none.

    A user has work when their unhandled events are ready (they have been quiet for
    ``quiet_seconds``, or their first one is ``max_wait_seconds`` old, or it is not a
    chat message), or a reply is due to be sent, or a send in doubt is due for a
    check, or a session is due to be closed and they have written nothing for
    ``close_quiet_seconds``. Reply work comes first, then the oldest event, and
    sessions last. The claim raises the fencing token.
    """
    row = await conn.fetchrow(
        """
        WITH due AS (
            SELECT e.user_id, min(e.id) AS first_id
            FROM events e
            WHERE e.processed_at IS NULL
            GROUP BY e.user_id
            HAVING bool_or(e.kind <> 'message')
                OR max(e.created_at) <= now() - make_interval(secs => $3)
                OR min(e.created_at) <= now() - make_interval(secs => $4)
            UNION ALL
            SELECT o.user_id, 0
            FROM outbound_messages o
            WHERE (o.status = 'draft' AND o.next_attempt_at <= now())
               OR (o.status = 'sending' AND o.check_after <= now())
            UNION ALL
            SELECT s.user_id, 9223372036854775807
            FROM sessions s
            JOIN conversations q ON q.user_id = s.user_id
            WHERE s.closed_at IS NULL AND s.close_after <= now()
              AND (q.last_user_message_at IS NULL
                   OR q.last_user_message_at <= now() - make_interval(secs => $5))
        ), pick AS (
            SELECT c.user_id
            FROM conversations c
            JOIN (SELECT user_id, min(first_id) AS first_id FROM due GROUP BY user_id) d
                USING (user_id)
            WHERE c.lock_expires_at IS NULL OR c.lock_expires_at <= now()
            ORDER BY d.first_id
            LIMIT 1
            FOR UPDATE OF c SKIP LOCKED
        )
        UPDATE conversations c
        SET lock_token = c.lock_token + 1, lock_owner = $1,
            lock_expires_at = now() + make_interval(secs => $2), updated_at = now()
        FROM pick
        WHERE c.user_id = pick.user_id
        RETURNING c.user_id, c.lock_token
        """,
        owner,
        lease_seconds,
        quiet_seconds,
        max_wait_seconds,
        close_quiet_seconds,
    )
    return Claim(row["user_id"], row["lock_token"], lease_seconds) if row else None


async def fence(conn: Connection, claim: Claim) -> Fenced | None:
    """Check that ``claim`` still holds, and extend its lease; None if it is stale.

    Must be the first statement of every transaction a worker writes for a user: it
    locks the conversations row, so a newer claim cannot slip in before the commit.
    """
    row = await conn.fetchrow(
        """
        UPDATE conversations
        SET lock_expires_at = GREATEST(lock_expires_at, now() + make_interval(secs => $3))
        WHERE user_id = $1 AND lock_token = $2
        RETURNING last_user_message_at, now() AS now
        """,
        claim.user_id,
        claim.token,
        claim.lease_seconds,
    )
    return Fenced(row["last_user_message_at"], row["now"]) if row else None


@contextlib.asynccontextmanager
async def fenced(pool: asyncpg.Pool, claim: Claim) -> AsyncGenerator[tuple[Connection, Fenced]]:
    """A transaction that only commits while ``claim`` still holds.

    Raises:
        LockLost: the claim is stale; nothing was written.
    """
    async with pool.acquire() as conn, conn.transaction():
        state = await fence(conn, claim)
        if state is None:
            raise LockLost(claim)
        yield conn, state


async def renew(conn: Connection, claims: Sequence[Claim]) -> set[int]:
    """Extend the lease of every claim that still holds; returns their user IDs.

    A lock that was given back is not taken again (its owner is empty).
    """
    if not claims:
        return set()
    rows = await conn.fetch(
        """
        UPDATE conversations c
        SET lock_expires_at = now() + make_interval(secs => held.lease)
        FROM unnest($1::bigint[], $2::bigint[], $3::int[]) AS held(user_id, token, lease)
        WHERE c.user_id = held.user_id AND c.lock_token = held.token
          AND c.lock_owner IS NOT NULL
        RETURNING c.user_id
        """,
        [c.user_id for c in claims],
        [c.token for c in claims],
        [c.lease_seconds for c in claims],
    )
    return {r["user_id"] for r in rows}


async def release(conn: Connection, claim: Claim, *, retry_in_seconds: float = 0) -> None:
    """Give the lock back, if it is still ours.

    After a failed turn, ``retry_in_seconds`` keeps the user unclaimable for a moment,
    so a turn that keeps failing is not started again every second.
    """
    await conn.execute(
        """
        UPDATE conversations
        SET lock_owner = NULL,
            lock_expires_at = CASE WHEN $3::float8 > 0
                                   THEN now() + make_interval(secs => $3::float8) END
        WHERE user_id = $1 AND lock_token = $2
        """,
        claim.user_id,
        claim.token,
        retry_in_seconds,
    )


async def release_host_locks(conn: Connection, host: str) -> int:
    """Free the locks a dead worker on this PC left behind (owners are "host:...").

    Only one worker runs per PC, so at start-up any lock owned by this host is stale.
    """
    result = await conn.execute(
        "UPDATE conversations SET lock_expires_at = NULL, lock_owner = NULL "
        "WHERE lock_expires_at IS NOT NULL AND starts_with(lock_owner, $1 || ':')",
        host,
    )
    return int(result.split()[-1])
