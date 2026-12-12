"""The browser tables (app/db/repos/browser.py): policies, the run queue and its leases."""

from uuid import uuid4

import asyncpg

from app.db.repos import browser
from tests.db.helpers import active_user, value


async def queue_one(db: asyncpg.Connection, user_id: int, sites: list[str], key=None):
    return await browser.queue(
        db,
        user_id=user_id,
        task_id=None,
        goal="Cheapest bus",
        sites=sites,
        answer_shape={"fare": "the fare"},
        tool_key=key or uuid4(),
    )


async def test_policies_match_the_closest_site_above(db: asyncpg.Connection) -> None:
    assert await browser.policy_of(db, "www.sbi.co.in") == "blocked"
    assert await browser.policy_of(db, "sbi.co.in") == "blocked"
    assert await browser.policy_of(db, "irctc.co.in") == "assist"
    assert await browser.policy_of(db, "redbus.in") == "read_only"
    await browser.set_policy(db, "redbus.in", "full", "checked")
    assert await browser.policy_of(db, "m.redbus.in") == "full"
    assert ("redbus.in", "full", "checked") in await browser.list_policies(db)


async def test_a_run_is_queued_once_per_tool_call(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    key = uuid4()
    first = await queue_one(db, user.id, ["redbus.in"], key)
    again = await queue_one(db, user.id, ["redbus.in"], key)
    assert first.id == again.id and first.status == "queued"
    assert await browser.queued_today(db, user.id) == 1


async def test_claim_finish_and_no_second_finish(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    run = await queue_one(db, user.id, ["redbus.in"])
    claimed = await browser.claim(db, lease_seconds=60)
    assert claimed is not None and claimed.id == run.id
    assert claimed.status == "running" and claimed.attempts == 1
    assert await browser.claim(db, lease_seconds=60) is None
    await browser.add_step(
        db, run_id=run.id, attempt=1, step=0, action="goto", args={"url": "https://redbus.in/"},
        url="https://redbus.in/", outcome="ok", note="Loaded.", latency_ms=900,
    )  # fmt: skip
    done = await browser.finish(
        db, run.id, 1, status="done", result={"fare": "₹780"}, fail_reason=None,
        steps=4, model_calls=3,
    )  # fmt: skip
    assert done is not None and done.result == {"fare": "₹780"} and done.finished_at
    assert await browser.finish(
        db, run.id, 1, status="failed", result=None, fail_reason="x", steps=0, model_calls=0
    ) is None  # fmt: skip
    assert await value(db, "SELECT count(*) FROM browser_steps WHERE run_id = $1", run.id) == 1


async def test_one_running_run_per_user_and_site(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    other = await active_user(db, phone="919800000002")
    await queue_one(db, user.id, ["redbus.in"])
    second = await queue_one(db, user.id, ["redbus.in", "abhibus.com"])
    third = await queue_one(db, user.id, ["ixigo.com"])
    theirs = await queue_one(db, other.id, ["redbus.in"])
    first = await browser.claim(db, lease_seconds=60)
    assert first is not None
    picked = [await browser.claim(db, lease_seconds=60) for _ in range(3)]
    ids = [run.id for run in picked if run is not None]
    assert ids == [third.id, theirs.id]  # the second shares redbus.in with the first
    assert second.id not in ids


async def test_a_dead_run_is_retried_once_then_failed(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    run = await queue_one(db, user.id, ["redbus.in"])
    await browser.claim(db, lease_seconds=60)
    await db.execute("UPDATE browser_runs SET lease_until = now() - interval '1 second'")
    retried = await browser.claim(db, lease_seconds=60)
    assert retried is not None and retried.id == run.id and retried.attempts == 2
    # The first worker comes back too late: its lease and its finish are refused.
    assert not await browser.renew(db, run.id, 1, lease_seconds=60)
    assert await browser.renew(db, run.id, 2, lease_seconds=60)
    await db.execute("UPDATE browser_runs SET lease_until = now() - interval '1 second'")
    assert await browser.claim(db, lease_seconds=60) is None
    failed = await browser.fail_dead(db)
    assert [r.id for r in failed] == [run.id] and failed[0].status == "failed"


async def test_cancel_stops_queued_and_running_runs(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    a = await queue_one(db, user.id, ["redbus.in"])
    b = await queue_one(db, user.id, ["ixigo.com"])
    await browser.claim(db, lease_seconds=60)
    assert sorted(await browser.cancel(db, user_id=user.id)) == sorted([a.id, b.id])
    assert not await browser.renew(db, a.id, 1, lease_seconds=60)
    assert await browser.claim(db, lease_seconds=60) is None


async def test_runs_and_steps_go_with_the_user(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    run = await queue_one(db, user.id, ["redbus.in"])
    await browser.add_step(
        db, run_id=run.id, attempt=1, step=0, action="goto", args={}, url="u",
        outcome="ok", note="", latency_ms=1,
    )  # fmt: skip
    await db.execute("DELETE FROM users WHERE id = $1", user.id)
    assert await value(db, "SELECT count(*) FROM browser_runs") == 0
    assert await value(db, "SELECT count(*) FROM browser_steps") == 0


async def test_a_task_can_wait_for_the_browser(db: asyncpg.Connection) -> None:
    user = await active_user(db)
    task_id = await value(
        db,
        "INSERT INTO tasks (user_id, goal, done_when, status, expires_at) "
        "VALUES ($1, 'g', 'd', 'waiting_browser', now() + interval '1 day') RETURNING id",
        user.id,
    )
    assert task_id
