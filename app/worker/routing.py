"""Reply routing (Phase 6): which of the user's messages code handles before the model,
in a fixed order.

1. A button press: ``apv:<approval>:ok|no`` decides an approval; ``ask:<question>:<n>``
   answers a task's question. (Reminder presses, ``rem:`` and ``chk:``, are handled by
   ``reminder_turn`` just before.) A stale or foreign one gets "no longer active".
2. A quoted reply to a task's question answers it.
3. A code a task waited for: hidden at ingest (``[otp]``), so here it is only hidden
   from the model, and a late one is answered.
4. A typed "yes" approves the waiting approval, if its message was the bot's last.
5. Everything else is ordinary chat.

Each routed message is hidden from the model and handled, with its answer drafted, in
one fenced transaction.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from app.agent import approvals as approval_flow
from app.core.logging import get_logger
from app.db.pool import Connection
from app.db.repos import approvals, conversations, events, messages, outbound, tasks
from app.db.repos.approvals import Approval
from app.db.repos.conversations import Claim
from app.db.repos.events import Event
from app.db.repos.messages import Inbound
from app.db.repos.users import Language, User
from app.messaging import commands
from app.messaging.fallbacks import language_for
from app.messaging.outbound import Outbox
from app.tasks import ops, otp
from app.tasks.states import IllegalChange
from app.tasks.texts import text

if TYPE_CHECKING:
    from app.worker.turn import TurnDeps

logger = get_logger("worker.routing")

_APPROVAL = re.compile(r"^apv:(\d+):(ok|no)$")
_ASK = re.compile(r"^ask:(\d+):(\d+)$")


@dataclass(frozen=True)
class Route:
    kind: str  # "approval", "choice", "quoted", "otp", "yes"
    target: int = 0
    value: str = ""
    approve: bool = False


def button_id(message: Inbound) -> str | None:
    payload = message.payload or {}
    found = payload.get("reply_id") or payload.get("payload")
    if message.type not in ("interactive", "button") or not isinstance(found, str):
        return None
    return found


def press_route(message: Inbound) -> Route | None:
    """The route of a press of one of our task or approval buttons."""
    found = button_id(message)
    if found is None:
        return None
    if match := _APPROVAL.match(found):
        return Route("approval", int(match.group(1)), approve=match.group(2) == "ok")
    if match := _ASK.match(found):
        return Route("choice", int(match.group(1)), match.group(2))
    if found.startswith(("apv:", "ask:")):
        return Route("stale")
    return None


async def handle(
    deps: "TurnDeps",
    claim: Claim,
    user: User,
    outbox: Outbox,
    batch: Sequence[Event],
    inbound: Sequence[Inbound],
) -> set[int]:
    """Route the messages of ``batch`` that code handles. Returns their event IDs.

    Raises:
        LockLost: another worker took over.
    """
    by_message = {m.id: m for m in inbound}
    handled: set[int] = set()
    for event in batch:
        if event.kind == approval_flow.CHECK_EVENT:
            handled.add(event.id)
            for draft in await _check(deps, claim, user, event):
                await outbox.send(draft)
            continue
        message = by_message.get(event.message_id) if event.message_id else None
        if message is None:
            continue
        route = await _route_of(deps, user, message, len(batch))
        if route is None:
            continue
        language = language_for(user.language, message.text or "")
        drafts, outside = await _apply(deps, claim, user, event, message, route, language)
        handled.add(event.id)
        for draft in drafts:
            await outbox.send(draft)
        if outside is not None:
            for draft in await _run_approved(deps, claim, user, outside, language):
                await outbox.send(draft)
    return handled


async def _route_of(
    deps: "TurnDeps", user: User, message: Inbound, batch_size: int
) -> Route | None:
    route = press_route(message)
    if route is not None:
        return route
    if message.type == "text" and message.text == otp.REDACTED:
        return Route("otp", value=str((message.payload or {}).get("otp", "used")))
    async with deps.pool.acquire() as conn:
        if message.reply_to_wa_id and message.text:
            asked = await tasks.input_quoted(conn, user.id, message.reply_to_wa_id)
            if asked is not None and asked.kind != "code":
                return Route("quoted", asked.id, message.text)
        if (
            batch_size == 1
            and message.type == "text"
            and commands.detect(message.text or "") == "yes"
            and await conversations.pending_command(conn, user.id) is None
        ):
            waiting = await approvals.waiting_for_user(conn, user.id)
            last = await approvals.last_outbound_id(conn, user.id)
            for approval in waiting:
                if approval.outbound_id is not None and approval.outbound_id == last:
                    return Route("yes", approval.id, approve=True)
    return None


async def _apply(
    deps: "TurnDeps",
    claim: Claim,
    user: User,
    event: Event,
    message: Inbound,
    route: Route,
    language: Language,
) -> tuple[list[int], approval_flow.Decided | None]:
    """Fenced: hide the message, mark its event handled, make the change, draft the
    answer. Returns the drafts, and an approved call that must still run outside."""
    async with conversations.fenced(deps.pool, claim) as (conn, state):
        await messages.mark_as_commands(conn, [message.id])
        await events.mark_processed(conn, user.id, [event.id])
        answer: str | None = None
        outside = None
        if route.kind in ("approval", "yes"):
            decided = await approval_flow.decide_in(
                conn,
                deps.registry,
                route.target,
                user.id,
                route.approve,
                state.now,
                language,
                pool=deps.pool,
                timezone=user.timezone,
            )
            answer = decided.reply or None
            if decided.run_outside:
                outside = decided
            logger.info("User %s: approval %s %s", user.id, route.target, decided.decision)
        elif route.kind in ("choice", "quoted"):
            answer = await _answer(conn, user, route)
        elif route.kind == "otp":
            answer = text("otp_late", language) if route.value == "late" else None
        else:
            answer = text("not_active", language)
        drafts = []
        if answer:
            drafts.append(
                await outbound.create_draft(conn, user_id=user.id, kind="notice", body=answer)
            )
        return drafts, outside


async def _answer(conn: Connection, user: User, route: Route) -> str | None:
    """A task's question answered by a press or a quoted reply; the task wakes."""
    language = language_for(user.language, route.value)
    asked = await tasks.get_input(conn, route.target, user_id=user.id, lock=True)
    if asked is None or asked.status != "waiting":
        return text("not_active", language)
    answer = route.value
    if route.kind == "choice":
        options = asked.options or []
        index = int(route.value)
        if not 0 <= index < len(options):
            return text("not_active", language)
        answer = options[index]
    task = await tasks.get(conn, asked.task_id, lock=True)
    if task is None or task.finished:
        return text("not_active", language)
    await tasks.answer_input(conn, asked.id, answer[:500])
    try:
        await ops.move(conn, task, "active")
    except IllegalChange:
        return text("not_active", language)
    await ops.wake(
        conn,
        user.id,
        ops.INPUT_EVENT,
        task_id=task.id,
        dedupe_key=f"input-answered:{asked.id}",
        payload={"input_id": asked.id},
    )
    return None  # the task's own run answers


async def _check(deps: "TurnDeps", claim: Claim, user: User, event: Event) -> list[int]:
    """An approved call whose worker died while it ran: what became of it, said once."""
    language = language_for(user.language, "")
    async with conversations.fenced(deps.pool, claim) as (conn, _):
        await events.mark_processed(conn, user.id, [event.id])
        approval_id = int((event.payload or {}).get("approval_id", 0))
        approval = await approvals.get(conn, approval_id, user_id=user.id)
    if approval is None or approval.status != "running":
        return []
    reply, result = await approval_flow.after_crash(
        deps.pool, deps.registry, approval, deps.now(), user.timezone, language
    )
    return await _record(deps, claim, user, approval, reply, result)


async def _run_approved(
    deps: "TurnDeps",
    claim: Claim,
    user: User,
    decided: approval_flow.Decided,
    language: Language,
) -> list[int]:
    """An approved call with an outside effect: run once (its row is ``running``,
    committed), then record how it ended and draft the answer."""
    approval = decided.approval
    assert approval is not None
    reply, result = await approval_flow.run_outside(
        deps.pool, deps.registry, approval, deps.now(), user.timezone, language
    )
    return await _record(deps, claim, user, approval, reply, result)


async def _record(
    deps: "TurnDeps",
    claim: Claim,
    user: User,
    approval: Approval,
    reply: str,
    result: dict[str, Any],
) -> list[int]:
    """How an approved call ended, and the answer that says so."""
    status = "done" if "output" in result else "failed"
    async with conversations.fenced(deps.pool, claim) as (conn, _):
        current = await approvals.get(conn, approval.id, user_id=user.id, lock=True)
        if current is None or current.status != "running":
            return []
        await approvals.decide(conn, approval.id, status, result=result)
        if approval.task_id is not None:
            await ops.wake(
                conn,
                user.id,
                ops.APPROVAL_EVENT,
                task_id=approval.task_id,
                dedupe_key=f"approval-decided:{approval.id}",
                payload={"approval_id": approval.id, "decision": status},
            )
        return [await outbound.create_draft(conn, user_id=user.id, kind="notice", body=reply)]
