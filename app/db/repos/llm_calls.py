"""The ``llm_calls`` table: one row per model call, and the shared limiter's counters.

Every row counts against the model's limits, whatever its status: a ``reserved`` row
left by a process that died may still have reached the provider.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, cast

from app.db.pool import Connection

# "memory" is summaries and fact extraction; "embed" is embeddings, which have their
# own model and so their own counters.
Purpose = Literal["chat", "task", "browser", "eval", "smoke", "memory", "embed"]
CallStatus = Literal["ok", "failed", "abandoned"]

# First key of the per-model advisory locks; the second is hashtext(model).
LIMITER_LOCK_NAMESPACE = 7301
# A 429 "per minute" from the provider pauses that model's calls for this long.
QUOTA_MINUTE_PAUSE_SECONDS = 60


@dataclass(frozen=True)
class Window:
    """A model's recent calls, as the limiter needs them."""

    minute_starts: list[datetime]  # start times in the last 60 s, oldest first
    today: int  # calls since the start of the quota day
    paused_until: datetime | None  # set after a 429 "per minute"
    day_exhausted: bool  # a 429 "per day" since the start of the quota day


async def lock_model(conn: Connection, model: str) -> None:
    """Serialise limiter decisions for ``model`` until the transaction ends.

    Its own statement, so the counting query that follows sees every row committed
    by whoever held the lock before.
    """
    await conn.execute(
        "SELECT pg_advisory_xact_lock($1, hashtext($2))", LIMITER_LOCK_NAMESPACE, model
    )


async def database_time(conn: Connection) -> datetime:
    return cast(datetime, await conn.fetchval("SELECT clock_timestamp()"))


async def window(conn: Connection, model: str, *, now: datetime, day_start: datetime) -> Window:
    row = await conn.fetchrow(
        """
        SELECT
            coalesce(array_agg(started_at ORDER BY started_at)
                     FILTER (WHERE started_at > $3::timestamptz - interval '60 seconds'), '{}')
                AS minute_starts,
            count(*) FILTER (WHERE started_at >= $2::timestamptz) AS today,
            max(coalesce(finished_at, started_at)) FILTER (WHERE error_code = 'quota_minute')
                + make_interval(secs => $4) AS paused_until,
            coalesce(bool_or(error_code = 'quota_day')
                     FILTER (WHERE started_at >= $2::timestamptz), false) AS day_exhausted
        FROM llm_calls
        WHERE model = $1
          AND started_at >= least($2::timestamptz, $3::timestamptz - interval '10 minutes')
        """,
        model,
        day_start,
        now,
        QUOTA_MINUTE_PAUSE_SECONDS,
    )
    assert row is not None  # an aggregate always returns one row
    return Window(
        minute_starts=list(row["minute_starts"]),
        today=row["today"],
        paused_until=row["paused_until"],
        day_exhausted=row["day_exhausted"],
    )


async def reserve(conn: Connection, *, model: str, purpose: Purpose, user_id: int | None) -> int:
    call_id = await conn.fetchval(
        "INSERT INTO llm_calls (user_id, purpose, model) VALUES ($1, $2, $3) RETURNING id",
        user_id,
        purpose,
        model,
    )
    return cast(int, call_id)


async def finish(
    conn: Connection,
    call_id: int,
    *,
    status: CallStatus,
    latency_ms: int,
    usage: dict[str, int] | None = None,
    finish_reason: str | None = None,
    error_code: str | None = None,
) -> None:
    usage = usage or {}
    await conn.execute(
        """
        UPDATE llm_calls
        SET status = $2, finished_at = clock_timestamp(), latency_ms = $3,
            input_tokens = $4, output_tokens = $5, thinking_tokens = $6, cached_tokens = $7,
            finish_reason = $8, error_code = $9
        WHERE id = $1 AND status = 'reserved'
        """,
        call_id,
        status,
        latency_ms,
        usage.get("input_tokens"),
        usage.get("output_tokens"),
        usage.get("thinking_tokens"),
        usage.get("cached_tokens"),
        finish_reason,
        error_code,
    )


async def mark_abandoned(conn: Connection, *, older_than_minutes: int) -> int:
    """Close reserved rows that no process will finish. They still count."""
    result = await conn.execute(
        "UPDATE llm_calls SET status = 'abandoned' WHERE status = 'reserved' "
        "AND started_at < now() - make_interval(mins => $1)",
        older_than_minutes,
    )
    return int(result.split()[-1])


async def delete_older_than(conn: Connection, *, days: int) -> int:
    result = await conn.execute(
        "DELETE FROM llm_calls WHERE started_at < now() - make_interval(days => $1)", days
    )
    return int(result.split()[-1])


EARLIER_KEY = " (earlier key)"


async def set_aside(conn: Connection, *, since: datetime) -> dict[str, int]:
    """The API key was replaced: calls since ``since`` no longer count against a
    model's limits. They stay as records, under the model name with ``EARLIER_KEY``
    appended. Returns how many calls of each model were set aside."""
    rows = await conn.fetch(
        """
        UPDATE llm_calls SET model = model || $2
        WHERE started_at >= $1 AND right(model, length($2)) <> $2
        RETURNING model
        """,
        since,
        EARLIER_KEY,
    )
    counts: dict[str, int] = {}
    for row in rows:
        model = row["model"].removesuffix(EARLIER_KEY)
        counts[model] = counts.get(model, 0) + 1
    return counts
