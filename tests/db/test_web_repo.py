"""The ``web_cache`` and ``search_usage`` tables, and the count of a user's web calls."""

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import asyncpg

from app.db.repos import web
from tests.db.helpers import active_user, value

KEY, OTHER_KEY = b"k" * 32, b"o" * 32
DECEMBER, JANUARY = date(2026, 12, 1), date(2027, 1, 1)


async def expire(db: asyncpg.Connection, key: bytes) -> None:
    await db.execute(
        "UPDATE web_cache SET expires_at = now() - interval '1 second' WHERE key = $1", key
    )


async def run_of(db: asyncpg.Connection, user_id: int) -> int:
    return await value(
        db,
        "INSERT INTO agent_runs (user_id, event_ids, status, finished_at) "
        "VALUES ($1, '{}', 'done', now()) RETURNING id",
        user_id,
    )


async def tool_call(
    db: asyncpg.Connection,
    run_id: int,
    name: str,
    *,
    status: str = "done",
    created_at: datetime | None = None,
) -> None:
    step = await value(db, "SELECT count(*) FROM tool_calls WHERE run_id = $1", run_id)
    await db.execute(
        "INSERT INTO tool_calls (run_id, step, position, call_id, name, risk, idem_key, "
        "status, args_redacted, created_at) "
        "VALUES ($1, $2, 0, 'call', $3, 'READ', $4, $5, '{}', coalesce($6, now()))",
        run_id,
        step,
        name,
        uuid4(),
        status,
        created_at,
    )


# -- search_usage --------------------------------------------------------------------------


async def test_searches_are_counted_up_to_the_limit(db: asyncpg.Connection) -> None:
    assert [await web.take_search(db, month=DECEMBER, limit=3) for _ in range(3)] == [True] * 3
    assert await web.searches_in(db, DECEMBER) == 3
    assert await web.take_search(db, month=DECEMBER, limit=3) is False
    assert await web.take_search(db, month=DECEMBER, limit=3) is False
    assert await web.searches_in(db, DECEMBER) == 3  # a refused search is not counted


async def test_a_new_month_starts_from_zero(db: asyncpg.Connection) -> None:
    assert await web.take_search(db, month=DECEMBER, limit=1)
    assert not await web.take_search(db, month=DECEMBER, limit=1)
    assert await web.searches_in(db, JANUARY) == 0
    assert await web.take_search(db, month=JANUARY, limit=1)
    assert await web.searches_in(db, JANUARY) == 1
    assert await web.searches_in(db, DECEMBER) == 1


async def test_a_limit_of_zero_never_counts(db: asyncpg.Connection) -> None:
    assert not await web.take_search(db, month=DECEMBER, limit=0)
    assert not await web.take_search(db, month=DECEMBER, limit=0)
    assert await web.searches_in(db, DECEMBER) == 0


# -- web_cache -----------------------------------------------------------------------------


async def test_kept_content_is_read_back(db: asyncpg.Connection) -> None:
    assert await web.cached(db, KEY) is None
    content = {"results": [{"url": "https://a.example/", "title": "ગુજરાત"}]}
    await web.keep(db, KEY, kind="search", content=content, ttl_s=3600)
    assert await web.cached(db, KEY) == content
    assert await web.cached(db, OTHER_KEY) is None
    seconds = await value(
        db, "SELECT extract(epoch FROM expires_at - fetched_at) FROM web_cache WHERE key = $1", KEY
    )
    assert 3590 <= float(seconds) <= 3610


async def test_expired_content_is_not_read(db: asyncpg.Connection) -> None:
    await web.keep(db, KEY, kind="page", content={"url": "u", "text": "t"}, ttl_s=3600)
    await expire(db, KEY)
    assert await web.cached(db, KEY) is None


async def test_keeping_again_refreshes(db: asyncpg.Connection) -> None:
    await web.keep(db, KEY, kind="page", content={"text": "old"}, ttl_s=3600)
    await expire(db, KEY)
    await web.keep(db, KEY, kind="page", content={"text": "new"}, ttl_s=3600)
    assert await web.cached(db, KEY) == {"text": "new"}
    assert await value(db, "SELECT count(*) FROM web_cache") == 1


async def test_delete_expired_removes_only_expired_rows(db: asyncpg.Connection) -> None:
    await web.keep(db, KEY, kind="search", content={"results": []}, ttl_s=3600)
    await web.keep(db, OTHER_KEY, kind="page", content={"text": "x"}, ttl_s=3600)
    await expire(db, KEY)
    assert await web.delete_expired(db) == 1
    assert await web.delete_expired(db) == 0
    assert await value(db, "SELECT array_agg(key) FROM web_cache") == [OTHER_KEY]


# -- web_calls_since -----------------------------------------------------------------------


async def test_web_calls_since_counts_the_users_web_calls(db: asyncpg.Connection) -> None:
    user = await active_user(db, "919800000051")
    other = await active_user(db, "919800000052")
    run, other_run = await run_of(db, user.id), await run_of(db, other.id)
    since = datetime.now(UTC) - timedelta(hours=1)

    await tool_call(db, run, "web_search")
    await tool_call(db, run, "fetch_page", status="failed")  # gave the user nothing
    await tool_call(db, run, "web_search", status="pending")
    await tool_call(db, run, "web_search", status="rejected")  # refused before it ran
    await tool_call(db, run, "remember")  # not a web call
    await tool_call(db, run, "web_search", created_at=since - timedelta(minutes=1))
    await tool_call(db, other_run, "web_search")
    await tool_call(db, other_run, "fetch_page")

    assert await web.web_calls_since(db, user.id, since) == 2
    assert await web.web_calls_since(db, other.id, since) == 2
    assert await web.web_calls_since(db, user.id, since - timedelta(hours=1)) == 3
    assert await web.web_calls_since(db, user.id, datetime.now(UTC) + timedelta(minutes=1)) == 0
