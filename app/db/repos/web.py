"""The ``web_cache`` and ``search_usage`` tables, and the per-user count of web calls.

The cache key is an HMAC made by the caller (``app/web/cache_key``); this module never
sees a query or an address. The search counter is raised *before* each call to the
provider, in one statement that also checks the limit, so neither a crash nor two
workers at once can overspend the month.
"""

import json
from datetime import date, datetime
from typing import Any, Literal, cast

from app.db.pool import Connection

CacheKind = Literal["search", "page"]
WEB_TOOLS = ("web_search", "fetch_page")


async def cached(conn: Connection, key: bytes) -> dict[str, Any] | None:
    """The cached content under ``key``, unless it has expired."""
    raw = await conn.fetchval(
        "SELECT content FROM web_cache WHERE key = $1 AND expires_at > now()", key
    )
    return cast(dict[str, Any], json.loads(raw)) if raw is not None else None


async def keep(
    conn: Connection, key: bytes, *, kind: CacheKind, content: dict[str, Any], ttl_s: int
) -> None:
    """Store (or refresh) ``content`` for ``ttl_s`` seconds."""
    await conn.execute(
        """
        INSERT INTO web_cache (key, kind, content, expires_at)
        VALUES ($1, $2, $3::jsonb, now() + make_interval(secs => $4))
        ON CONFLICT (key) DO UPDATE
        SET content = EXCLUDED.content, fetched_at = now(), expires_at = EXCLUDED.expires_at
        """,
        key,
        kind,
        json.dumps(content, ensure_ascii=False),
        float(ttl_s),
    )


async def delete_expired(conn: Connection) -> int:
    """Housekeeping: expired rows are never read; this removes them."""
    deleted = await conn.fetchval(
        "WITH gone AS (DELETE FROM web_cache WHERE expires_at <= now() RETURNING 1) "
        "SELECT count(*) FROM gone"
    )
    return cast(int, deleted)


async def take_search(conn: Connection, *, month: date, limit: int) -> bool:
    """Count one search for ``month`` (its first day). False, and nothing counted, when
    the month's ``limit`` is reached."""
    taken = await conn.fetchval(
        """
        INSERT INTO search_usage (month, searches) VALUES ($1, 1)
        ON CONFLICT (month) DO UPDATE SET searches = search_usage.searches + 1
        WHERE search_usage.searches < $2
        RETURNING searches
        """,
        month,
        limit,
    )
    if taken is None:
        return False
    if limit < 1:  # the insert path does not see the limit
        await conn.execute(
            "UPDATE search_usage SET searches = searches - 1 WHERE month = $1", month
        )
        return False
    return True


async def searches_in(conn: Connection, month: date) -> int:
    value = await conn.fetchval("SELECT searches FROM search_usage WHERE month = $1", month)
    return int(value or 0)


async def web_calls_since(conn: Connection, user_id: int, since: datetime) -> int:
    """The user's web calls (search and fetch) since ``since``, from the journal: the
    ones that worked, and the ones still running (this one among them). A failed call
    gave the user nothing and does not count (seen on 11 December 2026: an overloaded
    model failed a run of searches and used up the user's day)."""
    value = await conn.fetchval(
        """
        SELECT count(*) FROM tool_calls c JOIN agent_runs r ON r.id = c.run_id
        WHERE r.user_id = $1 AND c.name = ANY($2::text[]) AND c.created_at >= $3
          AND c.status IN ('pending', 'started', 'done', 'unknown')
        """,
        user_id,
        list(WEB_TOOLS),
        since,
    )
    return cast(int, value)
