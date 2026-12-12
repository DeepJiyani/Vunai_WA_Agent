"""The model's reply for one turn, through the agent loop (Phase 3).

A run is opened with the prompt frozen: the history, the memory block and the notes
the model saw. A worker that stops in the middle of a run leaves it open, and the next
turn on the same messages carries it on with the same prompt, so the model's own turns
still fit and no tool runs twice. The run is closed in the transaction that saves the
reply as a draft (``close_open_run``).
"""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from app.agent.db_journal import DbJournal, done_outcomes
from app.agent.digest import build_digest, with_report
from app.agent.loop import AgentLoop, Proposal
from app.agent.registry import ToolScope
from app.agent.tools import CHANGE_FACTS
from app.bot import context
from app.bot.prompt_loader import format_now
from app.bot.reply import BotReply, generate_reply
from app.core import crash_points
from app.core.exceptions import AppException
from app.core.logging import get_logger
from app.db.pool import Connection
from app.db.repos import agent_runs, conversations, messages, sessions, users
from app.db.repos.agent_runs import RunStatus
from app.db.repos.conversations import Claim
from app.db.repos.messages import Inbound
from app.db.repos.outbound import Kind
from app.db.repos.sessions import Session
from app.db.repos.users import User
from app.integrations.base import ChatMessage, Turn
from app.integrations.llm_limiter import DailyLimitReached, quota_day
from app.integrations.throttle import DailyQuotaExhausted
from app.memory import retrieval
from app.messaging import commands, fallbacks
from app.messaging.fallbacks import FallbackKey
from app.tasks.prompt import open_tasks_note
from app.worker import model_call

if TYPE_CHECKING:
    from app.worker.turn import TurnDeps

logger = get_logger("worker.agent_turn")

# When the model is overloaded the turn ends without a reply and runs again: after
# the first failed turn in 30 seconds, after the second in 90. The third is the last.
OVERLOAD_WAITS_S = (30.0, 90.0)


@dataclass(frozen=True)
class RetryLater:
    """The model is overloaded: keep the messages (and the run) open; run again later."""

    seconds: float


@dataclass(frozen=True)
class RunEnd:
    """How the open run is closed, together with the draft."""

    status: RunStatus
    digest: str | None
    read_outside: bool = False  # the run read web content: its reply is marked


@dataclass(frozen=True)
class Answer:
    """What the user gets for this turn."""

    body: str
    kind: Kind
    history_overflowed: bool = False  # older turns did not fit: fold them after the send
    run_end: RunEnd | None = None  # None: the run failed; its digest comes from the journal
    facts_changed: bool = False  # embed the user's new facts after the send
    proposals: tuple[Proposal, ...] = ()  # calls frozen for the user's approval (Phase 6)
    done_tools: tuple[str, ...] = ()  # the tools that ran, in order


@dataclass(frozen=True)
class FrozenPrompt:
    """What the model is shown for every call of a run."""

    now: datetime
    history: list[ChatMessage]
    memory: str
    turn_hint: str
    history_overflowed: bool
    facts: str = ""  # the user's stored facts only: what a search may not carry (Phase 5)
    outside: bool = False  # the prompt holds outside content (a browser result, Phase 8)

    def known_text(self) -> str:
        """What a reply may quote besides the tool results (the number check)."""
        return "\n".join(
            [format_now(self.now), self.memory, *(message.content for message in self.history)]
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "now": self.now.isoformat(),
            "history": [[m.role, m.content] for m in self.history],
            "memory": self.memory,
            "turn_hint": self.turn_hint,
            "history_overflowed": self.history_overflowed,
            "facts": self.facts,
            "outside": self.outside,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "FrozenPrompt":
        return cls(
            now=datetime.fromisoformat(data["now"]),
            history=[ChatMessage(role, content) for role, content in data["history"]],
            memory=data["memory"],
            turn_hint=data["turn_hint"],
            history_overflowed=data["history_overflowed"],
            facts=data.get("facts", ""),
            outside=data.get("outside", False),
        )


async def model_reply(
    deps: "TurnDeps",
    claim: Claim,
    user: User,
    chat: list[Inbound],
    typed: str,
    language: users.Language,
    earlier_turns: int,
    session: Session | None,
    command_note: str | None,
    event_ids: list[int],
    *,
    task_id: int | None = None,
    build: Callable[[], Awaitable[FrozenPrompt]] | None = None,
) -> Answer | RetryLater:
    """The model's reply, a fixed text if it cannot give one, or "try again later".

    The first turn on a message tries each model call up to three times within
    seconds. A later turn, which only runs because the model was overloaded or the
    worker stopped, tries once.

    A run that a task woke for (``task_id``) has no user message: ``build`` makes its
    prompt.

    Raises:
        LockLost: another worker took over; the run stays as it was.
    """
    async with deps.pool.acquire() as conn:
        run = await agent_runs.open_for(conn, user.id)
    if run is not None and run.turns and run.prompt is not None:
        prompt = FrozenPrompt.from_json(run.prompt)
        task_id = run.task_id
        logger.info("User %s: carrying on with agent run %s", user.id, run.id)
    else:  # a new run; one that never asked for a tool starts again with what waits now
        if build is not None:
            prompt = await build()
        else:
            prompt = await _build_prompt(deps, user, chat, typed, session, command_note)
        async with conversations.fenced(deps.pool, claim) as (conn, _):
            if run is not None:
                await agent_runs.drop_if_empty(conn, run.id)
            run = await agent_runs.open_run(
                conn,
                user_id=user.id,
                session_id=session.id if session else None,
                event_ids=event_ids,
                prompt=prompt.to_json(),
                task_id=task_id,
            )
        crash_points.reached("after_run_open")

    client = model_call.chat_client(deps.model, deps.limiter, user.id)
    specs = deps.registry.specs() or None
    attempts = model_call.MODEL_ATTEMPTS if earlier_turns == 0 else 1

    async def step(turns: Sequence[Turn], note: str | None) -> BotReply:
        hint = "\n\n".join(part for part in (prompt.turn_hint, note) if part)
        return await model_call.reply_with_retries(
            lambda: generate_reply(
                client,
                deps.bundle,
                [*prompt.history, *turns],
                now=prompt.now,
                turn_hint=hint,
                memory=prompt.memory,
                tools=specs,
                tool_choice="none" if note else "auto",
            ),
            attempts=attempts,
        )

    loop = AgentLoop(
        model=step,
        registry=deps.registry,
        journal=DbJournal(deps.pool, claim, run.id),
        scope=ToolScope(
            pool=deps.pool,
            user_id=user.id,
            session_id=run.session_id,
            now=deps.now().astimezone(ZoneInfo(user.timezone)),
            timezone=user.timezone,
            user_text=typed,
            # Only the stored facts: the summaries and headings of the memory block hold
            # common words ("cricket", "match"), which blocked ordinary searches.
            private_text="\n".join(filter(None, [prompt.facts, user.phone])),
            earlier_text="\n".join(m.content for m in prompt.history[-6:] if m.role == "user"),
            task_id=task_id,
        ),
        language=language,
        limits=deps.agent_limits,
        known_text=prompt.known_text(),
        approvals=True,
        outside_at_start=prompt.outside,
    )
    try:
        result = await loop.run()
    except DailyQuotaExhausted as exc:
        resets_at = quota_day(deps.now())[1]
        if isinstance(exc, DailyLimitReached):
            resets_at = exc.resets_at
        logger.warning("User %s: the model's calls for today are used up", user.id)
        time = fallbacks.clock_time(resets_at, user.timezone)
        body = await report_after(deps, user.id, "daily_limit", language, time=time)
        return Answer(body, "fallback")
    except AppException as exc:
        if model_call.is_overload(exc) and earlier_turns < len(OVERLOAD_WAITS_S):
            return RetryLater(OVERLOAD_WAITS_S[earlier_turns])
        logger.error("User %s: no reply from the model (%s)", user.id, exc.error_code)
        body = await report_after(deps, user.id, "model_failure", language)
        return Answer(body, "fallback")
    return Answer(
        result.text,
        "reply" if result.from_model else "fallback",
        history_overflowed=prompt.history_overflowed,
        run_end=RunEnd(result.status, result.digest, result.read_outside),
        facts_changed=bool(CHANGE_FACTS.intersection(result.done_tools)),
        proposals=result.proposals,
        done_tools=result.done_tools,
    )


async def _build_prompt(
    deps: "TurnDeps",
    user: User,
    chat: list[Inbound],
    typed: str,
    session: Session | None,
    command_note: str | None,
) -> FrozenPrompt:
    latest = chat[-1]
    async with deps.pool.acquire() as conn:
        rows = await messages.open_history(conn, user.id, up_to_id=latest.id)
        previous = await sessions.latest_summarised(conn, user.id)
        quoted = None
        if latest.reply_to_wa_id:
            quoted = await messages.quoted_text(conn, user.id, latest.reply_to_wa_id)
        actions: list[str] = []
        if session is not None:
            actions = await agent_runs.recent_digests(conn, session.id, limit=context.RECENT_RUNS)
        open_tasks = await open_tasks_note(conn, user.id)
    recalled = await retrieval.recall(deps.pool, deps.embedder, user.id, typed)
    now = deps.now()
    remembered = context.MemoryView(
        profile=recalled.profile,
        memories=recalled.memories,
        previous_summary=previous.summary if previous else None,
        previous_ended_at=previous.last_message_at if previous else None,
        rolling_summary=session.rolling_summary if session else None,
        recent_actions=actions,
    )
    built = context.build_context(
        rows,
        {m.id for m in chat},
        remembered,
        deps.bundle,
        budget=deps.context_token_budget,
        now=now,
    )
    notes = context.turn_notes(
        built.history,
        typed,
        [
            context.delay_note(now, latest.sent_at, deps.late_reply_minutes),
            context.quoted_note(quoted) if quoted else None,
            command_note,
            commands.privacy_hint(typed),
            open_tasks,
        ],
    )
    return FrozenPrompt(
        now=now,
        facts="\n".join([*recalled.profile, *recalled.memories]),
        history=list(built.history),
        memory=built.memory_block,
        turn_hint=notes,
        history_overflowed=bool(built.left_out_ids),
    )


async def build_wake_prompt(
    deps: "TurnDeps",
    user: User,
    session: Session | None,
    wake: str,
    recall_text: str,
    *,
    outside: bool = False,
) -> FrozenPrompt:
    """The prompt of a run a task woke for: the recent history, then the wake note in
    the place of a user message. ``outside``: the wake note carries outside content."""
    async with deps.pool.acquire() as conn:
        rows = await messages.open_history(conn, user.id)
        previous = await sessions.latest_summarised(conn, user.id)
        actions: list[str] = []
        if session is not None:
            actions = await agent_runs.recent_digests(conn, session.id, limit=context.RECENT_RUNS)
        open_tasks = await open_tasks_note(conn, user.id)
    recalled = await retrieval.recall(deps.pool, deps.embedder, user.id, recall_text)
    now = deps.now()
    remembered = context.MemoryView(
        profile=recalled.profile,
        memories=recalled.memories,
        previous_summary=previous.summary if previous else None,
        previous_ended_at=previous.last_message_at if previous else None,
        rolling_summary=session.rolling_summary if session else None,
        recent_actions=actions,
    )
    built = context.build_context(
        rows, set(), remembered, deps.bundle, budget=deps.context_token_budget, now=now
    )
    return FrozenPrompt(
        now=now,
        outside=outside,
        facts="\n".join([*recalled.profile, *recalled.memories]),
        history=[*built.history, ChatMessage("user", wake)],
        memory=built.memory_block,
        turn_hint=open_tasks or "",
        history_overflowed=False,
    )


async def report_after(
    deps: "TurnDeps", user_id: int, key: FallbackKey, language: users.Language, **values: str
) -> str:
    """A fixed text, followed by what the user's open run already did, if anything."""
    async with deps.pool.acquire() as conn:
        run = await agent_runs.open_for(conn, user_id)
        outcomes = await done_outcomes(conn, run.id) if run else []
    reports = [o.report for o in outcomes if o.report is not None]
    return with_report(fallbacks.fallback_text(key, language, **values), reports, language)


async def close_open_run(conn: Connection, user_id: int, end: RunEnd | None) -> None:
    """Inside the transaction that saves the draft: close the user's open run, if any.

    Without ``end`` the run failed; its digest still says what its tools did.
    """
    run = await agent_runs.open_for(conn, user_id)
    if run is None:
        return
    if end is None:
        outcomes = await done_outcomes(conn, run.id)
        end = RunEnd("failed", build_digest(o.digest_line for o in outcomes if o.digest_line))
    await agent_runs.finish(
        conn, run.id, status=end.status, digest=end.digest, read_outside=end.read_outside
    )
