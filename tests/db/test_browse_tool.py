"""The browse tool (app/agent/tools/browse.py): site policies, the daily limit, one run per
site, the lookup task it makes, and STOP ALL cancelling its runs."""

from datetime import datetime
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import asyncpg
import pytest

from app.agent.registry import ToolContext, ToolRefused
from app.agent.tools.browse import Browse, BrowseArgs
from app.db.repos import browser, tasks
from app.tasks import ops
from tests.db.helpers import active_user, value

TZ = "Asia/Kolkata"


def args(**fields: Any) -> BrowseArgs:
    return BrowseArgs(
        goal=fields.pop("goal", "Cheapest bus Ahmedabad to Mumbai on 20 December"),
        sites=fields.pop("sites", ["redbus.in"]),
        answer=fields.pop("answer", {"fare": "the cheapest fare", "departure": "its time"}),
        **fields,
    )


async def call(db: asyncpg.Connection, pool: asyncpg.Pool, user_id: int, a: BrowseArgs, key=None):
    ctx = ToolContext(
        pool=pool,
        user_id=user_id,
        session_id=None,
        key=key or uuid4(),
        now=datetime.now(ZoneInfo(TZ)),
        timezone=TZ,
    )
    async with db.transaction():
        return await Browse(runs_per_day=3).apply(db, ctx, a)


async def test_a_lookup_makes_a_waiting_task_and_one_run(
    db: asyncpg.Connection, db_pool: asyncpg.Pool
) -> None:
    user = await active_user(db)
    # The call runs once per key: its transaction commits with the journal row (Phase 3).
    out = await call(db, db_pool, user.id, args())
    assert len(out.payload["runs"]) == 1
    task = await tasks.get(db, out.payload["task"])
    assert task is not None and task.status == "waiting_browser"
    run = await browser.get(db, out.payload["runs"][0])
    assert run is not None and run.sites == ["redbus.in"] and run.task_id == task.id
    assert run.answer_shape == {"fare": "the cheapest fare", "departure": "its time"}
    assert await value(db, "SELECT count(*) FROM tasks WHERE user_id = $1", user.id) == 1


async def test_two_sites_queue_two_runs_for_one_task(
    db: asyncpg.Connection, db_pool: asyncpg.Pool
) -> None:
    user = await active_user(db)
    out = await call(db, db_pool, user.id, args(sites=["amazon.in", "www.flipkart.com"]))
    runs = [await browser.get(db, r) for r in out.payload["runs"]]
    assert [r.sites for r in runs if r] == [["amazon.in"], ["flipkart.com"]]
    assert {r.task_id for r in runs if r} == {out.payload["task"]}


async def test_blocked_sites_are_refused_and_assist_sites_are_a_link(
    db: asyncpg.Connection, db_pool: asyncpg.Pool
) -> None:
    user = await active_user(db)
    with pytest.raises(ToolRefused) as refused:
        await call(db, db_pool, user.id, args(sites=["onlinesbi.sbi"]))
    assert refused.value.code == "site_blocked"

    out = await call(db, db_pool, user.id, args(sites=["www.irctc.co.in"]))
    assert out.payload == {
        "browsed": False,
        "links": ["https://irctc.co.in/"],
        "note": "Hand the user the link.",
    }
    assert await value(db, "SELECT count(*) FROM browser_runs") == 0
    assert await value(db, "SELECT count(*) FROM tasks") == 0


async def test_the_daily_limit_counts_runs(db: asyncpg.Connection, db_pool: asyncpg.Pool) -> None:
    user = await active_user(db)
    await call(db, db_pool, user.id, args(sites=["amazon.in", "flipkart.com"]))
    await call(db, db_pool, user.id, args(sites=["redbus.in"]))
    with pytest.raises(ToolRefused) as refused:
        await call(db, db_pool, user.id, args(sites=["ixigo.com"]))
    assert refused.value.code == "browser_daily_limit"


async def test_closing_the_task_cancels_its_runs(
    db: asyncpg.Connection, db_pool: asyncpg.Pool
) -> None:
    user = await active_user(db)
    out = await call(db, db_pool, user.id, args())
    task = await tasks.get(db, out.payload["task"])
    assert task is not None
    async with db.transaction():
        await ops.close(db, task, "cancelled")
    run = await browser.get(db, out.payload["runs"][0])
    assert run is not None and run.status == "cancelled"
