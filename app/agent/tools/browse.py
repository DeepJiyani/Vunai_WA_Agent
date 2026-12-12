"""The browse tool (Phase 8): look something up by using a website, read-only.

It queues a browser job and the task waits for it (``waiting_browser``); the browser
worker runs the job and posts ``browser_done``, which wakes the task with the answer
(after the content firewall). With two sites it queues two jobs, which run in parallel
for a comparison.

It is a WRITE: after the run has read web content it asks the user's approval first
(Phase 6), so text on a page cannot send the browser anywhere by itself. Code checks
every site: ``blocked`` sites are refused, ``assist`` sites are handed over as a link
and never browsed.
"""

from typing import Any
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, Field

from app.agent.registry import Tool, ToolContext, ToolOutput, ToolRefused
from app.browser.sites import normal_site
from app.db.pool import Connection
from app.db.repos import browser, tasks
from app.tasks import ops
from app.tasks.states import Budgets, IllegalChange

BUDGETS = Budgets()
MAX_FIELDS = 6


class BrowseArgs(BaseModel):
    goal: str = Field(
        description="What to find out, in one sentence, with every value the site needs "
        "(route, date, product name, tracking number).",
        min_length=5,
        max_length=300,
    )
    sites: list[str] = Field(
        description="The website(s) to use, e.g. ['redbus.in']; two for a comparison.",
        min_length=1,
        max_length=2,
    )
    answer: dict[str, str] = Field(
        description="The answer's fields: name -> what it holds, "
        "e.g. {'fare': 'the cheapest fare with currency', 'departure': 'its time'}.",
        min_length=1,
        max_length=MAX_FIELDS,
    )
    task: int | None = Field(
        default=None, description="The task this lookup is for, if there is one already."
    )


class Browse(Tool[BrowseArgs]):
    name = "browse"
    description = (
        "Use a website to look something up when a search is not enough: a bus or flight "
        "search, a product page, a status or plan list. Read-only: it never buys, books, "
        "pays or signs in. The answer comes later as a task result; tell the user you are "
        "looking it up."
    )
    args = BrowseArgs
    risk = "WRITE"
    transactional = True
    timeout_s = 5.0

    def __init__(self, runs_per_day: int) -> None:
        self._runs_per_day = runs_per_day

    def redact(self, args: BrowseArgs) -> dict[str, Any]:
        return {"sites": args.sites, "fields": sorted(args.answer)}

    def summary(self, args: BrowseArgs, timezone: str) -> str:
        return f"Look up on {', '.join(args.sites)}: {args.goal}"

    async def apply(self, conn: Connection, ctx: ToolContext, args: BrowseArgs) -> ToolOutput:
        sites = list(dict.fromkeys(s for s in (normal_site(x) for x in args.sites) if s))
        if not sites:
            raise ToolRefused("bad_site", "Give websites as names like redbus.in.")
        answer = {
            "_".join(name.split())[:40]: " ".join(what.split())[:200]
            for name, what in args.answer.items()
            if name.strip()
        }
        if not answer:
            raise ToolRefused("no_answer_fields", "Say which fields the answer must have.")

        browsable, links = [], []
        for site in sites:
            policy = await browser.policy_of(conn, site)
            if policy == "blocked":
                raise ToolRefused(
                    "site_blocked",
                    f"{site} is not used by the browser (money or identity). Nothing started.",
                )
            if policy == "assist":
                links.append(f"https://{site}/")
            else:
                browsable.append(site)
        if not browsable:
            return ToolOutput(
                payload={"browsed": False, "links": links, "note": "Hand the user the link."},
                digest_line=f"Link for {', '.join(sites)} (not browsed)",
            )

        if await browser.queued_today(conn, ctx.user_id) + len(browsable) > self._runs_per_day:
            raise ToolRefused(
                "browser_daily_limit", "The browser can't be used any more today. Tell the user."
            )

        task = await self._task(conn, ctx, args)
        goal = " ".join(args.goal.split())
        runs = []
        for site in browsable:
            run = await browser.queue(
                conn,
                user_id=ctx.user_id,
                task_id=task.id,
                goal=goal,
                sites=[site],
                answer_shape=answer,
                tool_key=ctx.key
                if site == browsable[0]
                else uuid5(NAMESPACE_URL, f"{ctx.key}|{site}"),
            )
            runs.append(run.id)
        if task.status != "waiting_browser":
            try:
                await ops.move(conn, task, "waiting_browser")
            except IllegalChange as error:
                raise ToolRefused("illegal_change", f"{error}; nothing started.") from error
        return ToolOutput(
            payload={
                "task": task.id,
                "runs": runs,
                "sites": browsable,
                "links": links,
                "note": "Started. Tell the user you are looking it up; the answer comes later.",
            },
            digest_line=f"Looking it up on {', '.join(browsable)} (task {task.id})",
        )

    async def _task(self, conn: Connection, ctx: ToolContext, args: BrowseArgs) -> tasks.Task:
        task_id = args.task or ctx.task_id
        if task_id is not None:
            task = await tasks.get(conn, task_id, user_id=ctx.user_id, lock=True)
            if task is None or task.finished:
                raise ToolRefused("not_found", f"Task {task_id} is not open; nothing started.")
            return task
        if len(await tasks.open_for_user(conn, ctx.user_id)) >= BUDGETS.max_open:
            raise ToolRefused(
                "too_many_tasks",
                f"The user has {BUDGETS.max_open} open tasks already; they can cancel one.",
            )
        task = await tasks.add(
            conn,
            user_id=ctx.user_id,
            goal=" ".join(args.goal.split()),
            done_when="The lookup's answer is told to the user, with where it came from.",
            steps=["Look it up in the browser", "Tell the user the answer"],
            expires_at=ctx.now + BUDGETS.max_age,
            tool_key=uuid5(NAMESPACE_URL, f"{ctx.key}|task"),
            from_outside=ctx.run.tainted,
        )
        await ops.schedule_expiry(conn, task)
        return task
