"""Runs a task wakes for (Phase 6): a follow-up came due, the user decided on an
approval, or answered the task's question. There is no user message: the agent gets
the task and why it woke, and its reply is the task's progress or result.

- One task event per turn; a user message waiting at the same time goes first (the
  batch is chosen in ``turn.py``).
- Budgets are checked before the run: 40 model calls over the task's runs, and its
  7 days. A task over a budget fails with a fixed text saying what was done.
- At most one progress message per task every 10 minutes; a result always goes out.
  Outside the 24-hour window a result is held until the user writes, and when an
  update template is set, one template tells them it waits.
"""

from typing import TYPE_CHECKING

from app.core.logging import get_logger
from app.db.pool import Connection
from app.db.repos import agent_runs, conversations, events, outbound, tasks
from app.db.repos.conversations import Claim
from app.db.repos.events import Event
from app.db.repos.sessions import Session
from app.db.repos.tasks import Task
from app.db.repos.users import Language, User
from app.messaging.content import Content, Template, template_param
from app.messaging.fallbacks import language_for
from app.messaging.outbound import WINDOW, Outbox
from app.tasks import ops
from app.tasks.prompt import wake_reason, wake_text
from app.tasks.states import Budgets, IllegalChange
from app.tasks.texts import TextKey, text
from app.worker import agent_turn
from app.worker.commit import commit_answer

if TYPE_CHECKING:
    from app.worker.turn import TurnDeps

logger = get_logger("worker.task_turn")

BUDGETS = Budgets()
MAX_EVENT_ATTEMPTS = 3


def task_event(batch: list[Event]) -> Event | None:
    return next((e for e in batch if e.kind in ops.TASK_EVENTS), None)


async def handle(
    deps: "TurnDeps",
    claim: Claim,
    user: User,
    outbox: Outbox,
    event: Event,
    session: Session | None,
) -> float:
    """Run the agent for one task event. Returns the seconds to leave the user alone.

    Raises:
        LockLost: another worker took over; the run stays open for the next turn.
    """
    payload = event.payload or {}
    task_id = int(payload.get("task_id", 0))
    async with deps.pool.acquire() as conn:
        task = await tasks.get(conn, task_id, user_id=user.id)
        run = await agent_runs.open_for(conn, user.id)
    carrying_on = run is not None and run.turns and event.id in run.event_ids
    language = language_for(user.language, task.goal if task else "")

    if task is None or (task.finished and not carrying_on):
        await commit_answer(deps, claim, [event.id], body=None, session_id=None)
        return 0
    if event.attempts >= MAX_EVENT_ATTEMPTS:
        logger.error("User %s: task %s gave up after %s attempts", user.id, task.id, event.attempts)
        await commit_answer(
            deps, claim, [event.id], body=None, session_id=None, error="gave up on the task run"
        )
        return 0
    if not carrying_on:
        ended = await _check_budgets(deps, claim, user, task, event, language)
        if ended is not None:
            await outbox.send(ended)
            return 0

    async with deps.pool.acquire() as conn:
        reason = await wake_reason(conn, user.id, event.kind, payload, task)
        wake = await wake_text(conn, task, reason, language)

    async def build() -> agent_turn.FrozenPrompt:
        return await agent_turn.build_wake_prompt(
            deps, user, session, wake, task.goal, outside=event.kind == ops.BROWSER_EVENT
        )

    outcome = await agent_turn.model_reply(
        deps,
        claim,
        user,
        [],
        "",
        language,
        event.attempts,
        session,
        None,
        [event.id],
        task_id=task.id,
        build=build,
    )
    if isinstance(outcome, agent_turn.RetryLater):
        return outcome.seconds

    async with deps.pool.acquire() as conn:
        after = await tasks.get(conn, task.id)
    body: str | None = outcome.body.strip() or None
    is_result = after is not None and after.finished
    if body is not None and not is_result and outcome.kind == "reply":
        body = await _progress_allowed(deps, claim, task.id, body)
    drafts = await commit_answer(
        deps,
        claim,
        [event.id],
        body=body,
        session_id=session.id if session else None,
        kind=outcome.kind,
        run_end=outcome.run_end,
        proposals=outcome.proposals,
        language=language,
        timezone=user.timezone,
        task_id=task.id,
    )
    notice = await _after_run(
        deps, claim, event, is_result and body is not None, language, task.goal
    )
    if notice is not None:
        drafts.append(notice)
    for draft in drafts:
        await outbox.send(draft)
    await outbox.send_due()  # what a tool drafted itself, such as a link (Phase 7)
    logger.info(
        "User %s: task %s ran (%s), %s message(s)", user.id, task.id, event.kind, len(drafts)
    )
    return 0


async def _check_budgets(
    deps: "TurnDeps", claim: Claim, user: User, task: Task, event: Event, language: Language
) -> int | None:
    """Fenced: a task over a budget fails, with a fixed text; returns that draft."""
    async with conversations.fenced(deps.pool, claim) as (conn, state):
        locked = await tasks.get(conn, task.id, lock=True)
        if locked is None:
            return None
        calls = await tasks.model_calls(conn, locked.id)
        key: TextKey | None = None
        if calls >= BUDGETS.max_model_calls:
            key = "budget_used"
        elif state.now >= locked.expires_at:
            key = "task_expired"
        if key is None:
            if locked.status != "active":
                try:
                    await ops.move(conn, locked, "active")
                except IllegalChange:
                    pass
            return None
        logger.warning("User %s: task %s ended: %s", user.id, locked.id, key)
        body = await failed_text(conn, locked, key, language)
        await ops.close(conn, locked, "failed", fail_reason=key)
        await events.mark_processed(conn, user.id, [event.id])
        return await outbound.create_draft(conn, user_id=user.id, kind="notice", body=body)


async def failed_text(conn: Connection, task: Task, key: TextKey, language: Language) -> str:
    """The fixed text of a task that ran out of a budget, with what was done."""
    found = await tasks.steps(conn, task.id)
    done = [s.text for s in found if s.status == "done"]
    summary = ("Done: " + "; ".join(done) + ".") if done else ""
    return text(key, language, goal=task.goal[:120], done=summary).strip()


async def _progress_allowed(deps: "TurnDeps", claim: Claim, task_id: int, body: str) -> str | None:
    """A progress message goes out at most every 10 minutes per task."""
    async with conversations.fenced(deps.pool, claim) as (conn, state):
        task = await tasks.get(conn, task_id, lock=True)
        if task is None:
            return None
        last = task.last_progress_at
        if last is not None and state.now - last < BUDGETS.progress_every:
            logger.info("Task %s: progress message dropped (one per 10 minutes)", task_id)
            return None
        await tasks.mark_progress(conn, task_id)
        return body


async def _after_run(
    deps: "TurnDeps",
    claim: Claim,
    event: Event,
    result_sent: bool,
    language: Language,
    goal: str,
) -> int | None:
    """A code is forgotten once the task's run has had it. A result outside the window
    is held until the user writes; when an update template is set, one template tells
    them it waits, naming their request (Meta classes a notice that names nothing as
    Marketing). Returns that template's draft."""
    input_id = (event.payload or {}).get("input_id")
    async with conversations.fenced(deps.pool, claim) as (conn, state):
        if isinstance(input_id, int):
            await tasks.forget_code(conn, input_id)
        if not result_sent or not deps.update_template:
            return None
        last = state.last_user_message_at
        if last is not None and state.now - last < WINDOW:
            return None
        return await outbound.create_draft(
            conn,
            user_id=claim.user_id,
            kind="notice",
            body=text("update_notice", language, goal=template_param(goal)),
            content=Content(
                template=Template(deps.update_template, language, (template_param(goal),))
            ),
        )
