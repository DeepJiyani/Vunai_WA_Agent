"""The browser tables (Phase 8): site policies, browser runs and their steps.

A run is queued by the ``browse`` tool in the agent's transaction, taken by the browser
worker with ``FOR UPDATE SKIP LOCKED`` and a lease, and finished once. A run whose lease
ran out is taken again, once (``MAX_ATTEMPTS``); after that it is failed. One user never
has two running runs on the same site.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from app.db.pool import Connection

Policy = Literal["full", "read_only", "assist", "blocked"]
RunStatus = Literal["queued", "running", "done", "failed", "cancelled"]
DEFAULT_POLICY: Policy = "read_only"
MAX_ATTEMPTS = 2

_RUN = (
    "id, user_id, task_id, goal, sites, answer_shape, status, attempts, lease_until, "
    "result, fail_reason, steps, model_calls, tool_key, created_at, started_at, finished_at"
)


@dataclass(frozen=True)
class Run:
    id: int
    user_id: int
    task_id: int | None
    goal: str
    sites: list[str]
    answer_shape: dict[str, str]
    status: RunStatus
    attempts: int
    lease_until: datetime | None
    result: dict[str, Any] | None
    fail_reason: str | None
    steps: int
    model_calls: int
    tool_key: UUID | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


def _run(row) -> Run:
    return Run(**dict(row))


# --- site policies -------------------------------------------------------------------


async def policy_of(conn: Connection, site: str) -> Policy:
    """The policy of a site or of the closest site above it (``www.sbi.co.in`` gets
    the policy of ``sbi.co.in``); read-only when none is set."""
    labels = site.split(".")
    candidates = [".".join(labels[i:]) for i in range(len(labels) - 1)]
    row = await conn.fetchrow(
        "SELECT policy FROM site_policies WHERE site = ANY($1::text[]) "
        "ORDER BY length(site) DESC LIMIT 1",
        candidates,
    )
    return row["policy"] if row else DEFAULT_POLICY


async def set_policy(conn: Connection, site: str, policy: Policy, note: str | None) -> None:
    await conn.execute(
        """
        INSERT INTO site_policies (site, policy, note) VALUES ($1, $2, $3)
        ON CONFLICT (site) DO UPDATE SET policy = $2, note = $3, updated_at = now()
        """,
        site,
        policy,
        note,
    )


async def list_policies(conn: Connection) -> list[tuple[str, Policy, str | None]]:
    rows = await conn.fetch("SELECT site, policy, note FROM site_policies ORDER BY policy, site")
    return [(r["site"], r["policy"], r["note"]) for r in rows]


# --- runs ----------------------------------------------------------------------------


async def queue(
    conn: Connection,
    *,
    user_id: int,
    task_id: int | None,
    goal: str,
    sites: list[str],
    answer_shape: dict[str, str],
    tool_key: UUID,
) -> Run:
    """Queue a run once per tool call: a call repeated after a restart gets the same run."""
    row = await conn.fetchrow(
        f"""
        INSERT INTO browser_runs (user_id, task_id, goal, sites, answer_shape, tool_key)
        VALUES ($1, $2, $3, $4, $5, $6)
        ON CONFLICT (tool_key) DO NOTHING
        RETURNING {_RUN}
        """,
        user_id,
        task_id,
        goal,
        sites,
        answer_shape,
        tool_key,
    )
    if row is None:
        row = await conn.fetchrow(f"SELECT {_RUN} FROM browser_runs WHERE tool_key = $1", tool_key)
    return _run(row)


async def queued_today(conn: Connection, user_id: int) -> int:
    count = await conn.fetchval(
        "SELECT count(*) FROM browser_runs "
        "WHERE user_id = $1 AND created_at > now() - interval '1 day'",
        user_id,
    )
    return int(count or 0)


async def get(conn: Connection, run_id: int) -> Run | None:
    row = await conn.fetchrow(f"SELECT {_RUN} FROM browser_runs WHERE id = $1", run_id)
    return _run(row) if row else None


async def fail_dead(conn: Connection) -> list[Run]:
    """Runs whose worker died on their last attempt: failed now, for the caller to report."""
    rows = await conn.fetch(
        f"""
        UPDATE browser_runs
        SET status = 'failed', finished_at = now(), lease_until = NULL,
            fail_reason = 'the browser stopped twice'
        WHERE status = 'running' AND lease_until <= now() AND attempts >= {MAX_ATTEMPTS}
        RETURNING {_RUN}
        """
    )
    return [_run(r) for r in rows]


async def claim(conn: Connection, *, lease_seconds: int) -> Run | None:
    """The oldest run that may start: queued, or running with a lease that ran out (its
    worker died). Never a second run of a user on a site already in use."""
    row = await conn.fetchrow(
        f"""
        WITH pick AS (
            SELECT r.id FROM browser_runs r
            WHERE (r.status = 'queued'
                   OR (r.status = 'running' AND r.lease_until <= now()
                       AND r.attempts < {MAX_ATTEMPTS}))
              AND NOT EXISTS (
                  SELECT 1 FROM browser_runs busy
                  WHERE busy.user_id = r.user_id AND busy.id <> r.id
                    AND busy.status = 'running' AND busy.lease_until > now()
                    AND busy.sites && r.sites)
            ORDER BY r.created_at
            LIMIT 1
            FOR UPDATE SKIP LOCKED
        )
        UPDATE browser_runs b
        SET status = 'running', attempts = b.attempts + 1,
            lease_until = now() + make_interval(secs => $1),
            started_at = COALESCE(b.started_at, now())
        FROM pick
        WHERE b.id = pick.id
        RETURNING {", ".join(f"b.{c.strip()}" for c in _RUN.split(","))}
        """,
        lease_seconds,
    )
    return _run(row) if row else None


async def renew(conn: Connection, run_id: int, attempt: int, *, lease_seconds: int) -> bool:
    """Keep our lease; False when the run is no longer ours (cancelled, or retried)."""
    result = await conn.execute(
        """
        UPDATE browser_runs SET lease_until = now() + make_interval(secs => $3)
        WHERE id = $1 AND attempts = $2 AND status = 'running'
        """,
        run_id,
        attempt,
        lease_seconds,
    )
    return result.endswith(" 1")


async def release(conn: Connection, run_id: int, attempt: int) -> bool:
    """Give our run back for its retry now (the browser crashed); False if it is not ours
    or has no retry left."""
    result = await conn.execute(
        f"""
        UPDATE browser_runs SET lease_until = now()
        WHERE id = $1 AND attempts = $2 AND status = 'running' AND attempts < {MAX_ATTEMPTS}
        """,
        run_id,
        attempt,
    )
    return result.endswith(" 1")


async def add_step(
    conn: Connection,
    *,
    run_id: int,
    attempt: int,
    step: int,
    action: str,
    args: dict[str, Any],
    url: str,
    outcome: str,
    note: str,
    latency_ms: int,
) -> None:
    await conn.execute(
        """
        INSERT INTO browser_steps
            (run_id, attempt, step, action, args_redacted, url, outcome, note, latency_ms)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
        ON CONFLICT (run_id, attempt, step) DO NOTHING
        """,
        run_id,
        attempt,
        step,
        action,
        args,
        url[:500],
        outcome,
        note[:300],
        latency_ms,
    )


async def finish(
    conn: Connection,
    run_id: int,
    attempt: int,
    *,
    status: Literal["done", "failed"],
    result: dict[str, Any] | None,
    fail_reason: str | None,
    steps: int,
    model_calls: int,
) -> Run | None:
    """Close our run once; None when it is no longer ours."""
    row = await conn.fetchrow(
        f"""
        UPDATE browser_runs
        SET status = $3, result = $4, fail_reason = $5, steps = $6, model_calls = $7,
            finished_at = now(), lease_until = NULL
        WHERE id = $1 AND attempts = $2 AND status = 'running'
        RETURNING {_RUN}
        """,
        run_id,
        attempt,
        status,
        result,
        (fail_reason or "")[:300] or None,
        steps,
        model_calls,
    )
    return _run(row) if row else None


async def take_unreported(conn: Connection, task_id: int) -> list[int]:
    """The task's finished runs not yet reported, marked reported now; none while one
    of its runs is still open (the task wakes once, with every result)."""
    rows = await conn.fetch(
        """
        UPDATE browser_runs SET reported_at = now()
        WHERE task_id = $1 AND reported_at IS NULL AND status IN ('done', 'failed')
          AND NOT EXISTS (
              SELECT 1 FROM browser_runs o
              WHERE o.task_id = $1 AND o.status IN ('queued', 'running'))
        RETURNING id
        """,
        task_id,
    )
    return sorted(r["id"] for r in rows)


async def cancel(conn: Connection, *, user_id: int, task_id: int | None = None) -> list[int]:
    """Cancel a user's open runs (all, or one task's); the worker stops at its next step."""
    rows = await conn.fetch(
        """
        UPDATE browser_runs
        SET status = 'cancelled', finished_at = now(), lease_until = NULL
        WHERE user_id = $1 AND status IN ('queued', 'running')
          AND ($2::bigint IS NULL OR task_id = $2)
        RETURNING id
        """,
        user_id,
        task_id,
    )
    return [r["id"] for r in rows]


async def delete_old(conn: Connection, *, days: int) -> int:
    result = await conn.execute(
        "DELETE FROM browser_runs WHERE finished_at < now() - make_interval(days => $1)", days
    )
    return int(result.split()[-1])
