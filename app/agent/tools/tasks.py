"""The task tools (Phase 6): the agent's own notes about a goal it works on over
turns and days.

All but ``list_tasks`` and ``cancel_task`` are NOTE: they change only the task, never
the user's data or the world, so they run also after web content was read (what they
store then is marked as from outside). Status changes go through the state machine
(``app/tasks/states.py``), and a task closes as done only with evidence.
"""

from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agent.registry import NoArgs, Tool, ToolContext, ToolOutput, ToolRefused
from app.db.pool import Connection
from app.db.repos import tasks
from app.db.repos.tasks import Task
from app.reminders.schedule import ScheduleError, check_first, describe, parse_local
from app.tasks import ops
from app.tasks.states import Budgets, IllegalChange, evidence_problem

BUDGETS = Budgets()
TASK_ID = "The task's ID, from create_task or the open tasks in your instructions."


async def _open_task(conn: Connection, ctx: ToolContext, task_id: int) -> Task:
    task = await tasks.get(conn, task_id, user_id=ctx.user_id, lock=True)
    if task is None:
        raise ToolRefused("not_found", "No such task. See the open tasks in your instructions.")
    if task.finished:
        raise ToolRefused("task_closed", f"Task {task_id} is {task.status}; nothing changed.")
    if ctx.run.tainted and not task.from_outside:
        await tasks.mark_outside(conn, task.id)
    return task


async def _move(conn: Connection, task: Task, status: tasks.Status) -> None:
    try:
        await ops.move(conn, task, status)
    except IllegalChange as error:
        raise ToolRefused("illegal_change", f"{error}; nothing changed.") from error


def _plan(found: list[tasks.Step]) -> list[dict[str, Any]]:
    return [{"n": s.n, "text": s.text, "status": s.status} for s in found]


class CreateArgs(BaseModel):
    goal: str = Field(
        description="What the user wants reached, in one sentence.", min_length=1, max_length=300
    )
    done_when: str = Field(
        description="What must be true, and shown, for the goal to count as reached.",
        min_length=1,
        max_length=300,
    )
    steps: list[str] = Field(
        description="The plan: short steps in order.", min_length=1, max_length=10
    )


class CreateTask(Tool[CreateArgs]):
    name = "create_task"
    description = (
        "Start a task for a goal that needs several steps, waiting for a later time, or "
        "the user's choice (for example: check a price daily until it drops). Never for "
        "what you can answer or do now in this turn."
    )
    args = CreateArgs
    risk = "NOTE"
    transactional = True
    timeout_s = 5.0

    def redact(self, args: CreateArgs) -> dict[str, Any]:
        return {"steps": len(args.steps)}

    async def apply(self, conn: Connection, ctx: ToolContext, args: CreateArgs) -> ToolOutput:
        steps = [" ".join(s.split())[:200] for s in args.steps if s.strip()]
        if not steps:
            raise ToolRefused("no_steps", "Give at least one step; nothing was created.")
        if len(await tasks.open_for_user(conn, ctx.user_id)) >= BUDGETS.max_open:
            raise ToolRefused(
                "too_many_tasks",
                f"The user has {BUDGETS.max_open} open tasks already. Nothing was created; "
                "they can cancel one.",
            )
        task = await tasks.add(
            conn,
            user_id=ctx.user_id,
            goal=" ".join(args.goal.split()),
            done_when=" ".join(args.done_when.split()),
            steps=steps,
            expires_at=ctx.now + BUDGETS.max_age,
            tool_key=ctx.key,
            from_outside=ctx.run.tainted,
        )
        await ops.schedule_expiry(conn, task)
        return ToolOutput(
            payload={"task": task.id, "plan": _plan(await tasks.steps(conn, task.id))},
            digest_line=f"Task {task.id} started: {task.goal}",
        )


class UpdatePlanArgs(BaseModel):
    task: int = Field(description=TASK_ID)
    steps: list[str] = Field(
        description="The new open steps; done and skipped steps stay as they are.",
        min_length=1,
        max_length=10,
    )
    why: str = Field(description="Why the plan changes.", min_length=1, max_length=200)


class UpdatePlan(Tool[UpdatePlanArgs]):
    name = "update_plan"
    description = "Re-plan a task when a step failed or something changed."
    args = UpdatePlanArgs
    risk = "NOTE"
    transactional = True
    timeout_s = 5.0

    def redact(self, args: UpdatePlanArgs) -> dict[str, Any]:
        return {"task": args.task, "steps": len(args.steps)}

    async def apply(self, conn: Connection, ctx: ToolContext, args: UpdatePlanArgs) -> ToolOutput:
        task = await _open_task(conn, ctx, args.task)
        kept = [s for s in await tasks.steps(conn, task.id) if s.status != "open"]
        if len(kept) + len(args.steps) > 20:
            raise ToolRefused("too_many_steps", "A task has at most 20 steps; nothing changed.")
        plan = await tasks.replan(conn, task.id, [" ".join(s.split())[:200] for s in args.steps])
        return ToolOutput(
            payload={"task": task.id, "plan": _plan(plan)},
            digest_line=f"Task {task.id} re-planned: {args.why}",
        )


class StepArgs(BaseModel):
    task: int = Field(description=TASK_ID)
    n: int = Field(description="The step's number.", ge=1, le=20)
    evidence: str = Field(
        description="What shows it is done: the figure with its source and date, or what "
        "the user said.",
        min_length=1,
        max_length=500,
    )


class StepDone(Tool[StepArgs]):
    name = "step_done"
    description = "Mark a step of a task as done, with what shows it."
    args = StepArgs
    risk = "NOTE"
    transactional = True
    timeout_s = 5.0

    def redact(self, args: StepArgs) -> dict[str, Any]:
        return {"task": args.task, "n": args.n}

    async def apply(self, conn: Connection, ctx: ToolContext, args: StepArgs) -> ToolOutput:
        task = await _open_task(conn, ctx, args.task)
        if not await tasks.mark_step(conn, task.id, args.n, "done", args.evidence):
            raise ToolRefused("no_open_step", f"Step {args.n} is not an open step of the task.")
        return ToolOutput(
            payload={"task": task.id, "plan": _plan(await tasks.steps(conn, task.id))},
            digest_line=f"Task {task.id}: step {args.n} done",
        )


class SkipArgs(BaseModel):
    task: int = Field(description=TASK_ID)
    n: int = Field(description="The step's number.", ge=1, le=20)
    why: str = Field(description="Why it is skipped.", min_length=1, max_length=300)


class SkipStep(Tool[SkipArgs]):
    name = "skip_step"
    description = "Skip a step of a task that is no longer needed, with the reason."
    args = SkipArgs
    risk = "NOTE"
    transactional = True
    timeout_s = 5.0

    def redact(self, args: SkipArgs) -> dict[str, Any]:
        return {"task": args.task, "n": args.n}

    async def apply(self, conn: Connection, ctx: ToolContext, args: SkipArgs) -> ToolOutput:
        task = await _open_task(conn, ctx, args.task)
        if not await tasks.mark_step(conn, task.id, args.n, "skipped", args.why):
            raise ToolRefused("no_open_step", f"Step {args.n} is not an open step of the task.")
        return ToolOutput(
            payload={"task": task.id, "plan": _plan(await tasks.steps(conn, task.id))},
            digest_line=f"Task {task.id}: step {args.n} skipped",
        )


class AskArgs(BaseModel):
    task: int = Field(description=TASK_ID)
    question: str = Field(
        description="The question, short, in the user's language.", min_length=1, max_length=500
    )
    options: list[str] | None = Field(
        default=None,
        description="2 to 10 short choices, if there are a few clear ones; they become "
        "buttons. Leave out for a free answer.",
        max_length=10,
    )
    kind: Literal["choice", "text", "code"] = Field(
        default="text",
        description="choice (with options), text (a free answer) or code (a one-time code "
        "the user will receive).",
    )


class AskUser(Tool[AskArgs]):
    name = "ask_user"
    description = (
        "Ask the user something a task needs and wait for the answer; the task goes on "
        "when they answer. Code sends the question with its options after your reply, "
        "so do not repeat the question in your reply."
    )
    args = AskArgs
    risk = "NOTE"
    transactional = True
    timeout_s = 5.0

    def redact(self, args: AskArgs) -> dict[str, Any]:
        return {"task": args.task, "kind": args.kind, "options": len(args.options or ())}

    async def apply(self, conn: Connection, ctx: ToolContext, args: AskArgs) -> ToolOutput:
        task = await _open_task(conn, ctx, args.task)
        options = [" ".join(o.split())[:72] for o in args.options or () if o.strip()]
        kind = args.kind
        if options and len(options) < 2:
            options = []
        if kind == "choice" and not options:
            kind = "text"
        if options and kind != "choice":
            kind = "choice"
        await tasks.close_inputs(conn, task.id, "cancelled")  # one question at a time
        until = min(task.expires_at, ctx.now + BUDGETS.input_wait)
        asked = await tasks.add_input(
            conn,
            user_id=ctx.user_id,
            task_id=task.id,
            kind=kind,
            question=" ".join(args.question.split()),
            options=options or None,
            expires_at=until,
        )
        await _move(conn, task, "waiting_user")
        return ToolOutput(
            payload={"task": task.id, "question": asked.id, "waiting_for_user": True},
            digest_line=f"Task {task.id} asked the user: {asked.question}",
        )


class AnswerArgs(BaseModel):
    question: int = Field(description="The waiting question's ID, from your instructions.")
    answer: str = Field(
        description="The user's answer, as they gave it.", min_length=1, max_length=500
    )


class AnswerQuestion(Tool[AnswerArgs]):
    name = "answer_question"
    description = (
        "When the user's message answers a question a task is waiting on, record the "
        "answer; the task then goes on by itself."
    )
    args = AnswerArgs
    risk = "NOTE"
    transactional = True
    timeout_s = 5.0

    def redact(self, args: AnswerArgs) -> dict[str, Any]:
        return {"question": args.question}

    async def apply(self, conn: Connection, ctx: ToolContext, args: AnswerArgs) -> ToolOutput:
        asked = await tasks.get_input(conn, args.question, user_id=ctx.user_id, lock=True)
        if asked is None or asked.status != "waiting":
            raise ToolRefused("not_waiting", "No such waiting question; nothing changed.")
        if asked.kind == "code":
            raise ToolRefused("code", "A code is taken by code itself; do not repeat it.")
        task = await _open_task(conn, ctx, asked.task_id)
        await tasks.answer_input(conn, asked.id, args.answer)
        await _move(conn, task, "active")
        await ops.wake(
            conn,
            ctx.user_id,
            ops.INPUT_EVENT,
            task_id=task.id,
            dedupe_key=f"input-answered:{asked.id}",
            payload={"input_id": asked.id},
        )
        return ToolOutput(
            payload={"task": task.id, "answered": True},
            digest_line=f"Task {task.id}: the user answered",
        )


class FollowUpArgs(BaseModel):
    task: int = Field(description=TASK_ID)
    after_minutes: int | None = Field(
        default=None, description="Wake the task after this many minutes (at least 15)."
    )
    at: str | None = Field(
        default=None,
        description="Or a local date and time, YYYY-MM-DD HH:MM on the 24-hour clock.",
    )
    note: str = Field(
        description="What to do then, for yourself ('check the price again').",
        min_length=1,
        max_length=300,
    )


class FollowUp(Tool[FollowUpArgs]):
    name = "follow_up"
    description = (
        "Wake a task again later to carry on (for example check again tomorrow). Use it "
        "for the task's own work, never set_reminder. A new follow-up replaces the old one."
    )
    args = FollowUpArgs
    risk = "NOTE"
    transactional = True
    timeout_s = 5.0

    def redact(self, args: FollowUpArgs) -> dict[str, Any]:
        return {"task": args.task, "after_minutes": args.after_minutes, "at": args.at}

    async def apply(self, conn: Connection, ctx: ToolContext, args: FollowUpArgs) -> ToolOutput:
        task = await _open_task(conn, ctx, args.task)
        when: datetime
        if args.at is not None:
            try:
                when = check_first(parse_local(args.at), ctx.timezone, ctx.now)
            except ScheduleError as error:
                raise ToolRefused(error.code, error.detail) from error
        elif args.after_minutes is not None:
            when = ctx.now + timedelta(minutes=args.after_minutes)
        else:
            raise ToolRefused("no_time", "Give after_minutes or at; nothing was scheduled.")
        if when - ctx.now < BUDGETS.min_follow_up:
            raise ToolRefused("too_soon", "A follow-up is at least 15 minutes away.")
        if when > task.expires_at:
            raise ToolRefused(
                "too_late",
                f"The task ends {describe(task.expires_at, ctx.timezone)}; "
                "a follow-up must come before that.",
            )
        await ops.schedule_wake(conn, task, when, " ".join(args.note.split()))
        if task.status == "active":
            await _move(conn, task, "waiting_time")
        written = describe(when, ctx.timezone)
        return ToolOutput(
            payload={"task": task.id, "wakes": written},
            digest_line=f"Task {task.id} wakes {written}",
            checkable=(written,),
        )


class CompleteArgs(BaseModel):
    task: int = Field(description=TASK_ID)
    reached: bool = Field(
        description="True only if the goal's done condition is met now. False if it was "
        "not met and won't be (the task then ends as failed, never as done)."
    )
    result: str = Field(
        description="What was found or done, for the user.", min_length=1, max_length=1000
    )
    evidence: list[str] = Field(
        description="What shows it: source addresses with the figure and its date, or "
        "the user's answer. At least one.",
        max_length=10,
    )


class CompleteTask(Tool[CompleteArgs]):
    name = "complete_task"
    description = (
        "End a task with the result and the evidence. reached=true only when the done "
        "condition is met now (every step must be done or skipped first). If the goal is "
        "not met and cannot be, end it with reached=false and say so in the reply. If it is "
        "not met yet but may be later, don't end it: schedule a follow_up."
    )
    args = CompleteArgs
    risk = "NOTE"
    transactional = True
    timeout_s = 5.0

    def redact(self, args: CompleteArgs) -> dict[str, Any]:
        return {"task": args.task, "reached": args.reached, "evidence": len(args.evidence)}

    async def apply(self, conn: Connection, ctx: ToolContext, args: CompleteArgs) -> ToolOutput:
        task = await _open_task(conn, ctx, args.task)
        if not args.reached:
            # Seen on 11 December 2026: "petrol won't drop below 50" closed as done. A goal
            # that is not met ends failed, whatever the evidence.
            try:
                await ops.close(
                    conn,
                    task,
                    "failed",
                    result=args.result,
                    evidence=list(args.evidence),
                    fail_reason="goal not reached",
                )
            except IllegalChange as error:
                raise ToolRefused("illegal_change", f"{error}; nothing changed.") from error
            return ToolOutput(
                payload={"task": task.id, "done": False, "ended": "goal not reached"},
                digest_line=f"Task {task.id} ended, goal not reached: {args.result[:120]}",
            )
        problem = evidence_problem(list(args.evidence), await tasks.steps(conn, task.id))
        if problem is not None:
            raise ToolRefused("no_evidence", problem)
        try:
            await ops.close(conn, task, "done", result=args.result, evidence=list(args.evidence))
        except IllegalChange as error:
            raise ToolRefused("illegal_change", f"{error}; nothing changed.") from error
        return ToolOutput(
            payload={"task": task.id, "done": True},
            digest_line=f"Task {task.id} done: {args.result[:120]}",
        )


class ListTasks(Tool[NoArgs]):
    name = "list_tasks"
    description = "List the user's tasks: the open ones with their plans, and recent ones."
    args = NoArgs
    risk = "READ"
    timeout_s = 5.0

    async def run(self, ctx: ToolContext, args: NoArgs) -> ToolOutput:
        async with ctx.pool.acquire() as conn:
            found = await tasks.recent_for_user(conn, ctx.user_id, limit=8)
            shown = []
            for task in found:
                item: dict[str, Any] = {"id": task.id, "goal": task.goal, "status": task.status}
                if not task.finished:
                    item["plan"] = _plan(await tasks.steps(conn, task.id))
                elif task.result:
                    item["result"] = task.result[:200]
                shown.append(item)
        payload: dict[str, Any] = {"tasks": shown}
        if not shown:
            payload["note"] = "The user has no tasks."
        return ToolOutput(payload=payload)


class CancelArgs(BaseModel):
    task: int = Field(description=TASK_ID)


class CancelTask(Tool[CancelArgs]):
    name = "cancel_task"
    description = (
        "Cancel a task, with its follow-ups and questions: when the user asks, or when "
        "its goal cannot be reached."
    )
    args = CancelArgs
    risk = "NOTE"
    transactional = True
    timeout_s = 5.0

    def redact(self, args: CancelArgs) -> dict[str, Any]:
        return {"task": args.task}

    def summary(self, args: CancelArgs, timezone: str) -> str:
        return f"Cancel task {args.task}"

    async def apply(self, conn: Connection, ctx: ToolContext, args: CancelArgs) -> ToolOutput:
        task = await _open_task(conn, ctx, args.task)
        await ops.close(conn, task, "cancelled")
        return ToolOutput(
            payload={"task": task.id, "cancelled": True},
            digest_line=f"Task {task.id} cancelled: {task.goal}",
        )


def task_tools() -> list[Tool[Any]]:
    return [
        CreateTask(),
        UpdatePlan(),
        StepDone(),
        SkipStep(),
        AskUser(),
        AnswerQuestion(),
        FollowUp(),
        CompleteTask(),
        ListTasks(),
        CancelTask(),
    ]
