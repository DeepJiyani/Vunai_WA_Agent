"""Approvals (Phase 6): an action that needs the user's say is frozen and runs exactly
as shown, once.

- ``freeze``: the call's arguments as canonical JSON and their SHA-256, with a summary
  the tool's own code writes from them. Stored with the reply of the run that proposed
  it, in the same transaction.
- ``approve``: in one fenced transaction the approval must still wait, belong to the
  user, be unexpired and match its hash; the tool re-checks, then runs with exactly the
  frozen arguments. A tool whose effect lands outside our database is marked
  ``running`` and committed first, so after a crash it is never run a second time.
- Expiry: 15 minutes after Meta reports the message delivered, or after it was sent
  plus 5 minutes when no delivery status comes.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

import asyncpg
from pydantic import ValidationError

from app.agent.loop import Proposal
from app.agent.registry import Registry, ToolContext, ToolOutput, ToolRefused
from app.core.logging import get_logger
from app.db.pool import Connection
from app.db.repos import approvals, events, jobs
from app.db.repos.approvals import Approval
from app.db.repos.jobs import Job
from app.db.repos.users import Language
from app.messaging.content import MAX_BODY, Button, Content
from app.scheduler.jobs_loop import Finish
from app.tasks import ops
from app.tasks.texts import text

logger = get_logger("agent.approvals")

TTL = timedelta(minutes=15)
CHECK_AFTER = timedelta(minutes=10)  # an approved call takes seconds
CHECK_JOB = "approval_check"
CHECK_EVENT = "approval_check"
MAX_SUMMARY = 3000  # an email's whole body fits (approvals.summary allows 3000)
NO_STATUS_GRACE = timedelta(minutes=5)  # no delivery status: count from the send


def canonical(args: dict[str, Any]) -> str:
    """The one way the arguments are written: sorted keys, no spaces, unicode kept."""
    return json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def args_hash(args: dict[str, Any]) -> bytes:
    return hashlib.sha256(canonical(args).encode("utf-8")).digest()


@dataclass(frozen=True)
class Frozen:
    tool: str
    args: dict[str, Any]
    args_hash: bytes
    summary: str


def freeze(registry: Registry, proposal: Proposal, timezone: str) -> Frozen | None:
    """The proposal, frozen; None if the tool or its arguments are not valid any more."""
    tool = registry.get(proposal.tool)
    if tool is None:
        return None
    try:
        parsed = Registry.parse(tool, proposal.args)
    except ValidationError:
        return None
    args = parsed.model_dump(mode="json")
    summary = tool.summary(parsed, timezone)
    if proposal.note:
        summary = f"{summary}\n\n{proposal.note}"
    return Frozen(tool.name, args, args_hash(args), summary[:MAX_SUMMARY])


def messages(approval: Approval, language: Language) -> list[tuple[str, Content | None]]:
    """The approval message and its two buttons. A summary too long for a message with
    buttons (an email's whole body) goes first as text of its own; the buttons follow."""
    body = text("approval", language, summary=approval.summary)
    buttons = Content(
        buttons=(
            Button(f"apv:{approval.id}:ok", text("button_approve", language)),
            Button(f"apv:{approval.id}:no", text("button_cancel", language)),
        )
    )
    if len(body) <= MAX_BODY:
        return [(body, buttons)]
    return [(body, None), (text("approval_above", language), buttons)]


async def schedule_expiry(
    conn: Connection, approval: Approval, at: datetime, *, attempt: int = 0
) -> None:
    """The check that expires the approval (``attempt``: a check that came too early
    schedules the next one under a key of its own)."""
    await jobs.schedule(
        conn,
        kind=ops.APPROVAL_EXPIRE_JOB,
        at=at,
        user_id=approval.user_id,
        payload={"approval_id": approval.id},
        dedupe_key=f"approval-expire:{approval.id}:{attempt}",
    )


async def deadline(conn: Connection, approval: Approval) -> datetime | None:
    """When the approval expires; None while its message has not gone out."""
    if approval.delivered_at is not None:
        return approval.delivered_at + TTL
    sent = await approvals.sent_at(conn, approval)
    if sent is None:
        return None
    return sent + NO_STATUS_GRACE + TTL


Decision = Literal["done", "cancelled", "expired", "failed", "not_active"]


@dataclass(frozen=True)
class Decided:
    """What a press did, and the fixed text that answers it."""

    decision: Decision
    reply: str
    approval: Approval | None = None
    run_outside: bool = False  # Approve: the tool must still run outside the transaction


async def decide_in(
    conn: Connection,
    registry: Registry,
    approval_id: int,
    user_id: int,
    approve: bool,
    now: datetime,
    language: Language,
    *,
    pool: asyncpg.Pool,
    timezone: str,
) -> Decided:
    """Inside the caller's fenced transaction: cancel, or approve and run the frozen
    call (a call whose effect lands in our database runs here, in the same
    transaction; one with an outside effect is only marked ``running``)."""
    approval = await approvals.get(conn, approval_id, user_id=user_id, lock=True)
    if approval is None or approval.status != "waiting":
        return Decided("not_active", text("not_active", language), approval)
    limit = await deadline(conn, approval)
    if limit is not None and now > limit:
        await approvals.decide(conn, approval.id, "expired")
        await _wake_task(conn, approval, "expired")
        return Decided("expired", text("approval_expired", language), approval)
    if not approve:
        await approvals.decide(conn, approval.id, "cancelled")
        await _wake_task(conn, approval, "cancelled")
        return Decided("cancelled", text("approval_cancelled", language), approval)

    tool = registry.get(approval.tool)
    if tool is None or args_hash(approval.args) != approval.args_hash:
        logger.error("Approval %s: tool missing or arguments changed; not run", approval.id)
        return await _failed(conn, approval, language, "it no longer matches what was shown")
    try:
        parsed = Registry.parse(tool, approval.args)
    except ValidationError:
        return await _failed(conn, approval, language, "it is no longer valid")
    ctx = _context(pool, approval, now, timezone)
    reason = await tool.recheck(ctx, parsed)
    if reason is not None:
        return await _failed(conn, approval, language, reason)
    if not tool.transactional:
        await approvals.decide(conn, approval.id, "running")
        await jobs.schedule(  # if the worker dies while it runs, this finds out later
            conn,
            kind=CHECK_JOB,
            at=now + CHECK_AFTER,
            user_id=approval.user_id,
            payload={"approval_id": approval.id},
            dedupe_key=f"approval-check:{approval.id}",
        )
        return Decided("done", "", approval, run_outside=True)
    try:
        async with conn.transaction():  # a savepoint: a refused effect leaves nothing behind
            output = await tool.apply(conn, ctx, parsed)
    except ToolRefused as refused:
        return await _failed(conn, approval, language, refused.detail)
    await approvals.decide(conn, approval.id, "done", result={"output": output.payload})
    await _wake_task(conn, approval, "done")
    return Decided("done", text("approved_done", language, summary=approval.summary), approval)


async def run_outside(
    pool: asyncpg.Pool,
    registry: Registry,
    approval: Approval,
    now: datetime,
    timezone: str,
    language: Language,
) -> tuple[str, dict[str, Any]]:
    """Run an approved call with an outside effect (its row is ``running``, committed).
    Returns the fixed text and what to store."""
    tool = registry.get(approval.tool)
    assert tool is not None
    parsed = Registry.parse(tool, approval.args)
    try:
        output: ToolOutput = await tool.run(_context(pool, approval, now, timezone), parsed)
    except ToolRefused as refused:
        return text("approval_failed", language, reason=refused.detail), {"error": refused.code}
    except Exception as exc:  # it may or may not have acted: never run again
        logger.error("Approved call %s failed: %s", approval.id, type(exc).__name__)
        return (
            text("approval_failed", language, reason="the outcome is not known"),
            {"error": "unknown"},
        )
    return text("approved_done", language, summary=approval.summary), {"output": output.payload}


async def check_job(pool: asyncpg.Pool, job: Job) -> Finish:
    """An approved call still ``running`` long after it started: its worker died. The
    worker finds out what happened (a job never calls an outside service)."""

    async def finish(conn: Connection) -> None:
        approval_id = int((job.payload or {})["approval_id"])
        approval = await approvals.get(conn, approval_id, lock=True)
        if approval is None or approval.status != "running":
            return
        await events.insert(
            conn,
            user_id=approval.user_id,
            kind=CHECK_EVENT,
            payload={"approval_id": approval.id},
            dedupe_key=f"approval-check:{approval.id}",
        )

    return finish


async def after_crash(
    pool: asyncpg.Pool,
    registry: Registry,
    approval: Approval,
    now: datetime,
    timezone: str,
    language: Language,
) -> tuple[str, dict[str, Any]]:
    """What became of an approved call whose worker died while it ran: asked of the
    tool (an email is looked for in the Sent folder). Never runs it again."""
    tool = registry.get(approval.tool)
    found: ToolOutput | None = None
    try:
        if tool is None:
            raise NotImplementedError
        found = await tool.find_by_key(_context(pool, approval, now, timezone), approval.key)
    except Exception as exc:  # it cannot tell: the outcome stays unknown
        logger.error("Approval %s: outcome not known: %s", approval.id, type(exc).__name__)
        return (
            text("approval_failed", language, reason="the outcome is not known"),
            {"error": "unknown"},
        )
    if found is None:
        return text("approval_failed", language, reason="it was not done"), {"error": "not_done"}
    return text("approved_done", language, summary=approval.summary), {"output": found.payload}


async def _failed(conn: Connection, approval: Approval, language: Language, reason: str) -> Decided:
    await approvals.decide(conn, approval.id, "failed", result={"error": reason})
    await _wake_task(conn, approval, "failed")
    return Decided("failed", text("approval_failed", language, reason=reason), approval)


async def _wake_task(conn: Connection, approval: Approval, decision: str) -> None:
    if approval.task_id is None:
        return
    await ops.wake(
        conn,
        approval.user_id,
        ops.APPROVAL_EVENT,
        task_id=approval.task_id,
        dedupe_key=f"approval-decided:{approval.id}",
        payload={"approval_id": approval.id, "decision": decision},
    )


def _context(pool: asyncpg.Pool, approval: Approval, now: datetime, timezone: str) -> ToolContext:
    return ToolContext(
        pool=pool,
        user_id=approval.user_id,
        session_id=None,
        key=approval.key,
        now=now.astimezone(ZoneInfo(timezone)),
        timezone=timezone,
        approved=True,
        task_id=approval.task_id,
    )


async def store(
    conn: Connection,
    registry: Registry,
    proposals: tuple[Proposal, ...],
    *,
    user_id: int,
    task_id: int | None,
    run_id: int | None,
    timezone: str,
) -> list[Approval]:
    """Inside the transaction that saves the run's reply: the run's proposals, frozen."""
    stored: list[Approval] = []
    for proposal in proposals:
        frozen = freeze(registry, proposal, timezone)
        if frozen is None:
            logger.warning("A proposal for %s could not be frozen; dropped", proposal.tool)
            continue
        stored.append(
            await approvals.add(
                conn,
                user_id=user_id,
                task_id=task_id,
                run_id=run_id,
                tool=frozen.tool,
                args=frozen.args,
                args_hash=frozen.args_hash,
                summary=frozen.summary,
                key=uuid4(),
            )
        )
    return stored
