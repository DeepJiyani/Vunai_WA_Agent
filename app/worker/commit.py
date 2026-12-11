"""Saving what a turn answers, in one fenced transaction: the reply as a draft, the
events it handled, the end of the agent run, and what the run left for the user to
answer (Phase 6): a task's question with its options, and actions frozen for approval
with Approve and Cancel.

Nothing here sends: the caller sends the drafts, in the order returned.
"""

from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING, cast

from app.agent import approvals as approval_flow
from app.agent.loop import Proposal
from app.db.pool import Connection
from app.db.repos import (
    agent_runs,
    approvals,
    conversations,
    events,
    messages,
    outbound,
    tasks,
    undo,
)
from app.db.repos.conversations import Claim
from app.db.repos.outbound import Kind
from app.db.repos.tasks import Input
from app.db.repos.users import Language
from app.messaging.content import (
    MAX_BODY,
    MAX_BUTTON_TITLE,
    MAX_BUTTONS,
    Button,
    Content,
    ListMenu,
    ListRow,
)
from app.tasks.texts import text
from app.vault.texts import text as vault_text
from app.worker import agent_turn

if TYPE_CHECKING:
    from app.worker.turn import TurnDeps


def question_content(asked: Input, language: Language) -> Content:
    """A question's options: buttons when up to three short ones, else a list."""
    options = asked.options or []
    if not options:
        return Content()
    if len(options) <= MAX_BUTTONS and all(len(o) <= MAX_BUTTON_TITLE for o in options):
        return Content(
            buttons=tuple(Button(f"ask:{asked.id}:{n}", o) for n, o in enumerate(options))
        )
    rows = tuple(
        ListRow(f"ask:{asked.id}:{n}", option[:24], option[:72] if len(option) > 24 else "")
        for n, option in enumerate(options)
    )
    return Content(menu=ListMenu(text("list_button", language), rows))


async def commit_answer(
    deps: "TurnDeps",
    claim: Claim,
    event_ids: list[int],
    *,
    body: str | None,
    session_id: int | None,
    kind: Kind = "reply",
    error: str | None = None,
    run_end: agent_turn.RunEnd | None = None,
    proposals: Sequence[Proposal] = (),
    language: Language = "en",
    timezone: str = "Asia/Kolkata",
    task_id: int | None = None,
) -> list[int]:
    """Fenced: save the reply as a draft, mark exactly these events handled, close the
    user's open agent run (as failed when ``run_end`` is None), and write the messages
    for its questions and approvals. Returns the drafts in the order to send.

    The reply joins the session of the messages it answers.
    """
    async with conversations.fenced(deps.pool, claim) as (conn, _):
        run = await agent_runs.open_for(conn, claim.user_id)
        run_id = run.id if run else None
        if run is not None and run.task_id is not None:
            task_id = run.task_id
        await agent_turn.close_open_run(conn, claim.user_id, run_end)
        drafts: list[int] = []
        undos = await undo.take_unoffered(conn, claim.user_id)
        reply_content = None
        if body is not None and kind == "reply" and len(undos) == 1 and len(body) <= MAX_BODY:
            reply_content = Content(buttons=(undo_button(undos[0], language),))
            undos = []
        if body is not None:
            # Fixed texts are not part of the chat history the model sees.
            message_id = None
            if kind == "reply":
                message_id = await messages.insert_reply(
                    conn,
                    user_id=claim.user_id,
                    text=body,
                    session_id=session_id,
                    from_outside=run_end is not None and run_end.read_outside,
                )
            drafts.append(
                await outbound.create_draft(
                    conn,
                    user_id=claim.user_id,
                    kind=kind,
                    body=body,
                    message_id=message_id,
                    content=reply_content,
                )
            )
        for offer in undos:  # several changes, or a reply too long for a button
            drafts.append(
                await outbound.create_draft(
                    conn,
                    user_id=claim.user_id,
                    kind="notice",
                    body=vault_text("undo_offer", language, label=offer.label),
                    content=Content(buttons=(undo_button(offer, language),)),
                )
            )
        drafts += await _questions(conn, claim.user_id, language, session_id)
        drafts += await _approvals(
            conn, deps, claim.user_id, proposals, language, timezone, task_id, run_id
        )
        # Whatever waited for a YES is off: the user wrote something else.
        await conversations.clear_pending_command(conn, claim.user_id)
        handled = await events.mark_processed(conn, claim.user_id, event_ids, error=error)
        if handled != len(event_ids):
            raise RuntimeError(
                f"user {claim.user_id}: {handled} of {len(event_ids)} events were still open"
            )
        return drafts


async def _questions(
    conn: Connection, user_id: int, language: Language, session_id: int | None
) -> list[int]:
    """The messages of the questions the run asked (one per question)."""
    drafts: list[int] = []
    for asked in await tasks.unsent_inputs(conn, user_id):
        message_id = await messages.insert_reply(
            conn, user_id=user_id, text=asked.question, session_id=session_id
        )
        draft = await outbound.create_draft(
            conn,
            user_id=user_id,
            kind="reply",
            body=asked.question,
            message_id=message_id,
            content=question_content(asked, language),
        )
        await tasks.set_input_outbound(conn, asked.id, draft)
        drafts.append(draft)
    return drafts


async def _approvals(
    conn: Connection,
    deps: "TurnDeps",
    user_id: int,
    proposals: Sequence[Proposal],
    language: Language,
    timezone: str,
    task_id: int | None,
    run_id: int | None,
) -> list[int]:
    """The run's proposals, frozen, each with its message and its expiry check."""
    if not proposals:
        return []
    stored = await approval_flow.store(
        conn,
        deps.registry,
        tuple(proposals),
        user_id=user_id,
        task_id=task_id,
        run_id=run_id,
        timezone=timezone,
    )
    if task_id is not None and stored:
        task = await tasks.get(conn, task_id, lock=True)
        if task is not None and task.status == "active":
            await tasks.set_status(conn, task.id, "waiting_approval")
    drafts: list[int] = []
    now = cast(datetime, await conn.fetchval("SELECT now()"))
    for approval in stored:
        for body, content in approval_flow.messages(approval, language):
            draft = await outbound.create_draft(
                conn, user_id=user_id, kind="notice", body=body, content=content
            )
            drafts.append(draft)
        await approvals.set_outbound(conn, approval.id, draft)  # the one with the buttons
        await approval_flow.schedule_expiry(
            conn, approval, now + approval_flow.NO_STATUS_GRACE + approval_flow.TTL
        )
    return drafts


def undo_button(offer: undo.Undo, language: str) -> Button:
    return Button(f"und:{offer.id}", vault_text("button_undo", language))
