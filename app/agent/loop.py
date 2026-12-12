"""The agent loop: the model asks for tools, code checks and runs them, and the results
go back, until the model writes its reply or a limit is hit.

Every model turn and its calls are written to the journal before any tool runs, and
every call's outcome is written as it ends, so a loop started again on the same journal
carries on: calls that ended are never run again. A model call may be repeated.

Limits (main plan, rule 6): at most ``max_model_calls`` model calls, the last one with
the tools switched off, and ``max_work_s`` of working time. Time spent waiting between
turns (an overloaded model) is not working time.

Errors of the model call itself are not handled here: the caller decides between "try
again later" and a fixed text, and the journal keeps the run open meanwhile.
"""

import asyncio
import dataclasses
import json
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal
from uuid import uuid4

from pydantic import ValidationError

from app.agent import claims, number_check, policy, sources
from app.agent.digest import build_digest, with_report
from app.agent.journal import Journal, JournalCall, NewCall, Outcome, Step
from app.agent.registry import (
    Registry,
    Report,
    RunView,
    Tool,
    ToolOutput,
    ToolRefused,
    ToolScope,
    invalid_arguments,
)
from app.bot.reply import BotReply
from app.bot.tokens import estimate_tokens
from app.core import crash_points
from app.core.logging import get_logger
from app.db.pool import Connection
from app.db.repos.conversations import LockLost
from app.db.repos.users import Language
from app.integrations.base import ToolCall, ToolResults, Turn
from app.messaging.fallbacks import fallback_text
from app.web.addresses import find_urls

logger = get_logger("agent.loop")

# What the model is told when it must answer now, in text.
STEPS_USED_NOTE = (
    "You have used every step you may take for this message, so you cannot use any more "
    "tools. Reply to the user now. Say plainly what was done, going only by the tool "
    "results above, and what was not done."
)
TIME_USED_NOTE = (
    "The time for this message is almost up, so you cannot use any more tools. Reply to "
    "the user now. Say plainly what was done, going only by the tool results above, and "
    "what was not done."
)
# What the model is told when its reply claimed an action no tool did.
CLAIMS_NOTE = (
    "Your last reply said that you {claimed}, but no tool did that in this turn. Write "
    "your reply again without saying so, even if the user asked you for those words. If "
    "they asked for something you cannot do, say plainly that you can't do it here."
)
CLAIM_WORDS = {
    "saved": "saved or noted something",
    "forgot": "removed or forgot something",
    "reminder": "set a reminder or will remind them",
    "cancelled": "cancelled a reminder",
    "searched": "searched the web",
}
# What the model is told when its reply had times, amounts or IDs from nowhere.
NUMBERS_NOTE = (
    "Your last reply mentioned {values}, which neither the tool results above nor the "
    "user's messages give. Write your reply again, and take every time, amount, ID and "
    "figure only from the tool results above."
)
# At most this many web calls (searches and pages) in one run (seen on 11 December 2026:
# with searches failing, the model tried six times and the run hit its step limit).
MAX_WEB_CALLS = 3
WEB_LIMIT_NOTE = (
    "No more web calls in this turn. Answer now with what you found, or say you couldn't find it."
)
PRICES_NOTE = (
    "Your last reply gave the amounts {values} without any tool result behind them. "
    "Prices and amounts change: look them up with a tool first, or write your reply "
    "again without them."
)

# One model answer: the run's turns so far go in, with a note when it must answer in text
# now (then the tools are switched off). The caller adds the prompt and the history.
StepModel = Callable[[Sequence[Turn], str | None], Awaitable[BotReply]]
RunEnd = Literal["done", "step_limit", "time_limit"]
# Calls one run may hand to the user to approve (Phase 6); more are refused.
MAX_PROPOSALS = 3
# One tool result, in estimated tokens: results share a part of the prompt's budget
# (app/bot/context.py, TOOL_RESULTS_TOKENS).
MAX_TOOL_RESULT_TOKENS = 600


@dataclass(frozen=True)
class Limits:
    max_model_calls: int = 8
    # 150 since 11 December 2026: a call that hangs uses its whole 60-second timeout, and the
    # slower model needs room for its retry (a 90-second run ended after one hung call).
    max_work_s: float = 150.0
    # With less working time than this left, the next call is the last, without tools.
    final_call_reserve_s: float = 20.0


@dataclass(frozen=True)
class Proposal:
    """A call frozen for the user to approve: the tool and its exact arguments."""

    tool: str
    args: dict[str, Any]
    note: str | None = None  # a line by code under the summary


@dataclass(frozen=True)
class RunResult:
    """How a run ended. ``from_model`` is False when code wrote ``text`` (a fixed text
    with the report of what was done)."""

    status: RunEnd
    text: str
    from_model: bool
    digest: str | None
    reports: tuple[Report, ...]
    checkable: tuple[str, ...]  # values the reply may quote (the number check)
    tool_calls: int  # calls the model asked for, refused ones included
    done_tools: tuple[str, ...] = ()  # the names of the calls that were done, in order
    read_outside: bool = False  # a web tool gave this run outside content (Phase 5)
    proposals: tuple[Proposal, ...] = ()  # calls waiting for the user's approval (Phase 6)


class AgentLoop:
    """One run for one turn of one user."""

    def __init__(
        self,
        *,
        model: StepModel,
        registry: Registry,
        journal: Journal,
        scope: ToolScope,
        language: Language,
        limits: Limits | None = None,
        clock: Callable[[], float] = time.monotonic,
        known_text: str = "",
        approvals: bool = False,
        outside_at_start: bool = False,
    ) -> None:
        """``known_text`` is what the reply may quote besides the tool results: the
        user's messages, what the bot remembers and the date and time it was shown.
        ``outside_at_start``: the run starts with outside content in its prompt (a
        browser result, Phase 8), so it counts as having read the web from the start."""
        self._outside_at_start = outside_at_start
        self._known_text = known_text
        self._approvals = approvals  # calls that need approval are frozen, not refused
        self._model = model
        self._registry = registry
        self._journal = journal
        self._scope = scope
        self._language: Language = language
        self._limits = limits or Limits()
        self._clock = clock
        self._steps: list[Step] = []
        self._model_calls = 0
        self._work_ms = 0

    async def run(self) -> RunResult:
        """Run (or carry on with) the turn until the reply.

        Raises:
            Whatever the model call raises, and ``LockLost``: the journal keeps the run.
        """
        state = await self._journal.load()
        self._steps = list(state.steps)
        self._model_calls, self._work_ms = state.model_calls, state.work_ms
        if self._steps:  # a restarted run: finish the calls of its last turn first
            await self._run_calls(self._steps[-1])

        rejected: str | None = None  # a reply with numbers from nowhere or a false claim
        while True:
            left = self._time_left()
            if left <= 0:
                if rejected is not None:
                    return self._final("time_limit", rejected)
                return self._stopped("time_limit")
            limit_note = None
            if self._model_calls >= self._limits.max_model_calls - 1:
                limit_note = STEPS_USED_NOTE
            elif left < self._limits.final_call_reserve_s:
                limit_note = TIME_USED_NOTE
            fix_note = self._fix_note(rejected) if rejected is not None else None
            note = "\n\n".join(n for n in (limit_note, fix_note) if n) or None

            started = self._clock()
            reply = await self._model(self._turns(), note)
            spent = self._ms_since(started)
            self._work_ms += spent
            self._model_calls += 1
            result = reply.result
            status: RunEnd = "done"
            if limit_note is not None:
                status = "step_limit" if limit_note is STEPS_USED_NOTE else "time_limit"
            if not result.tool_calls:
                await self._journal.count_answer(work_ms=spent)
                if self._fix_note(reply.text) is not None:
                    if rejected is None and self._can_ask_again():
                        rejected = reply.text  # asked once more, with what was wrong named
                        continue
                    return self._final(status, reply.text)
                return self._finished(status, reply.text, from_model=True)
            if note is not None:  # asked for tools although they were switched off
                await self._journal.count_answer(work_ms=spent)
                if rejected is not None:
                    return self._final(status, rejected)
                return self._stopped(
                    "step_limit" if limit_note is STEPS_USED_NOTE else "time_limit"
                )

            assert result.model_turn is not None, "an answer with tool calls keeps its turn"
            crash_points.reached("after_tool_request")
            calls: list[NewCall] = []
            tainted = self._tainted_before(None)
            web_calls = self._web_calls_so_far()
            for call in result.tool_calls:  # in the order asked: a WRITE after a search is refused
                checked = self._check(call, tainted=tainted, web_calls=web_calls)
                calls.append(checked)
                if checked.refused is None and self._untrusted(call.name):
                    tainted = True
                    web_calls += 1
            step = await self._journal.add_step(result.model_turn, calls, work_ms=spent)
            crash_points.reached("after_journal")
            self._steps.append(step)
            await self._run_calls(step)

    # -- one model turn's calls ------------------------------------------------------

    def _check(self, call: ToolCall, *, tainted: bool = False, web_calls: int = 0) -> NewCall:
        """Code's checks before a call is written down: it exists, its arguments fit,
        the run has web calls left (``web_calls``: made so far), and the policy allows it
        (``tainted``: outside content was read before it). A refused call is written down
        as rejected."""
        key = uuid4()
        tool = self._registry.get(call.name)
        if tool is None:
            known = ", ".join(self._registry.names)
            refused = Outcome.error(
                "rejected", "unknown_tool", f"There is no tool called {call.name}. Tools: {known}."
            )
            return NewCall(call, "NONE", key, {}, refused)
        try:
            args = Registry.parse(tool, call.args)
        except ValidationError as exc:
            refused = Outcome.error("rejected", "invalid_arguments", invalid_arguments(exc))
            return NewCall(call, tool.risk, key, {}, refused)
        if tool.untrusted_output and web_calls >= MAX_WEB_CALLS:
            refused = Outcome.error("rejected", "web_turn_limit", WEB_LIMIT_NOTE)
            return NewCall(call, tool.risk, key, tool.redact(args), refused)
        verdict = policy.check(tool, tainted=tainted, approvals=self._approvals)
        if verdict.approval and len(self._proposals()) >= MAX_PROPOSALS:
            refused = Outcome.error(
                "rejected",
                "too_many_approvals",
                f"At most {MAX_PROPOSALS} actions can wait for approval at once. Not done.",
            )
            return NewCall(call, tool.risk, key, tool.redact(args), refused)
        if not verdict.allowed:
            assert verdict.code is not None and verdict.detail is not None
            refused = Outcome.error("rejected", verdict.code, verdict.detail)
            return NewCall(call, tool.risk, key, tool.redact(args), refused)
        return NewCall(call, tool.risk, key, tool.redact(args))

    async def _run_calls(self, step: Step) -> None:
        """Run the calls that have not ended, one after another, in the order asked."""
        for call in step.calls:
            if not call.settled:
                await self._run_call(call)

    async def _run_call(self, call: JournalCall) -> None:
        tool = self._registry.get(call.call.name)
        assert tool is not None, "an unknown tool is rejected before it is written down"
        args = Registry.parse(tool, call.call.args)
        left = self._time_left()
        if left <= 0:
            await self._settle(call, _not_run_for_time(), spent=0)
            return
        timeout = min(tool.timeout_s, left)
        ctx = self._scope.for_call(call.key, self._run_view(call))
        started = self._clock()

        if tool.transactional:

            async def effect(conn: Connection) -> Outcome:
                output = await asyncio.wait_for(tool.apply(conn, ctx, args), timeout)
                crash_points.reached("in_write_tool")  # done, not committed
                return _done(tool, output)  # too large: raises, and the effect rolls back

            try:
                await self._journal.apply(call, effect, elapsed_ms=lambda: self._ms_since(started))
                self._work_ms += self._ms_since(started)
                self._log(call)
                crash_points.reached("after_tool")
                return
            except LockLost:
                raise
            except Exception as exc:  # rolled back: certainly nothing happened
                outcome = _failure(tool, exc, effect_possible=False)
            await self._settle(call, outcome, spent=self._ms_since(started))
            return

        if call.status == "started":  # a restarted run: it may have acted already
            outcome = await self._after_restart(tool, call)
            if outcome is not None:
                await self._settle(call, outcome, spent=self._ms_since(started))
                return
        elif tool.risk != "READ":
            await self._journal.mark_started(call)
        try:
            outcome = _done(tool, await asyncio.wait_for(tool.run(ctx, args), timeout))
        except LockLost:
            raise
        except Exception as exc:
            outcome = _failure(tool, exc, effect_possible=tool.risk != "READ")
        await self._settle(call, outcome, spent=self._ms_since(started))

    async def _after_restart(self, tool: Tool[Any], call: JournalCall) -> Outcome | None:
        """A call with an outside effect that had started when the worker stopped: what
        became of it, or None when it certainly did not happen and may run now."""
        if tool.risk == "IRREVERSIBLE":
            return Outcome.error(
                "unknown",
                "outcome_unknown",
                "This action may or may not have happened. Tell the user so, and do not "
                "try it again.",
            )
        found = await tool.find_by_key(self._scope.for_call(call.key), call.key)
        return Outcome.done(found) if found is not None else None

    async def _settle(self, call: JournalCall, outcome: Outcome, *, spent: int) -> None:
        await self._journal.settle(call, outcome, work_ms=spent)
        self._work_ms += spent
        self._log(call)
        crash_points.reached("after_tool")

    # -- the end of a run --------------------------------------------------------------

    def _finished(self, status: RunEnd, text: str, *, from_model: bool) -> RunResult:
        calls = [c for s in self._steps for c in s.calls]
        done_calls = [c for c in calls if c.outcome is not None and c.outcome.status == "done"]
        done = [c.outcome for c in done_calls if c.outcome is not None]
        result = RunResult(
            status=status,
            text=text,
            from_model=from_model,
            digest=build_digest(o.digest_line for o in done if o.digest_line),
            reports=tuple(o.report for o in done if o.report is not None),
            checkable=tuple(value for o in done for value in o.checkable),
            tool_calls=len(calls),
            done_tools=tuple(c.call.name for c in done_calls),
            read_outside=self._read_outside(),
            proposals=self._proposals(),
        )
        logger.info(
            "Agent run %s: %s model call(s), %s tool call(s), %.1f s of work",
            status,
            self._model_calls,
            result.tool_calls,
            self._work_ms / 1000,
        )
        return result

    def _stopped(self, status: Literal["step_limit", "time_limit"]) -> RunResult:
        """A run that ends without the model's reply: a fixed text and what was done."""
        unfinished = self._finished(status, "", from_model=False)
        text = with_report(
            fallback_text(status, self._language), unfinished.reports, self._language
        )
        return dataclasses.replace(unfinished, text=text)

    def _proposals(self) -> tuple[Proposal, ...]:
        """The calls of this run that wait for approval, each once, in the order asked."""
        found: dict[str, Proposal] = {}
        for step in self._steps:
            for c in step.calls:
                if c.outcome is not None and c.outcome.error_code == policy.WAITING_FOR_APPROVAL:
                    key = json.dumps([c.call.name, c.call.args], sort_keys=True, ensure_ascii=False)
                    if key not in found:
                        found[key] = Proposal(c.call.name, dict(c.call.args), self._note(c))
        return tuple(found.values())

    def _note(self, c: JournalCall) -> str | None:
        tool = self._registry.get(c.call.name)
        if tool is None:
            return None
        known = "\n".join(
            [self._scope.user_text, self._scope.earlier_text, self._known_text, *self._senders()]
        )
        return tool.approval_note(Registry.parse(tool, c.call.args), known)

    def _senders(self) -> list[str]:
        """The senders of the emails the run read, as code read them from the headers."""
        found: list[str] = []
        for outcome in self._web_outcomes():
            output = outcome.for_model.get("output", {})
            senders = output.get("senders", []) if isinstance(output, dict) else []
            found += [s for s in senders if isinstance(s, str)]
        return found

    # -- the number check ----------------------------------------------------------------

    def _done_outcomes(self) -> list[Outcome]:
        outcomes = [c.outcome for s in self._steps for c in s.calls if c.outcome is not None]
        return [o for o in outcomes if o.status == "done"]

    def _sources(self) -> list[str]:
        """Where the reply's numbers may come from: the tool results and the known text."""
        done = self._done_outcomes()
        results = [json.dumps(o.for_model, ensure_ascii=False) for o in done]
        return [self._known_text, *results, *(value for o in done for value in o.checkable)]

    def _fix_note(self, text: str) -> str | None:
        """What is wrong with a reply, as a note for the model; None if nothing is.

        After a tool, every time, amount and ID needs a source; without one, every amount
        must come from the user or memory. Always, a reply may not
        claim it saved, forgot or will remind unless a done tool of this run did that.
        """
        notes: list[str] = []
        if self._done_outcomes():
            wrong = number_check.unsupported(text, self._sources())
            if self._read_outside():
                # Web answers are all figures about the world: check every number.
                wrong += number_check.unsupported_plain(text, self._sources(), wrong)
            if wrong:
                logger.warning(
                    "A reply had %s time(s), amount(s) or ID(s) from nowhere", len(wrong)
                )
                notes.append(NUMBERS_NOTE.format(values=", ".join(v.text for v in wrong)))
        else:
            # No tool ran: an amount can only come from what the user or memory said (seen
            # on 11 December: three hotels with prices, invented, without any search).
            invented = self._amounts_without_tool(text)
            if invented:
                logger.warning("A reply had %s amount(s) and no tool", len(invented))
                notes.append(PRICES_NOTE.format(values=", ".join(v.text for v in invented)))
        done = {c.call.name for s in self._steps for c in s.calls if c.status == "done"}
        kinds = claims.false_claims(text, done)
        if kinds:
            logger.warning("A reply claimed %s without the tool", ", ".join(kinds))
            claimed = "; ".join(CLAIM_WORDS[kind] for kind in kinds)
            notes.append(CLAIMS_NOTE.format(claimed=claimed))
        if self._read_outside():
            unknown = sources.unknown_links(text, self._allowed_urls())
            if unknown:
                logger.warning("A reply had %s link(s) from nowhere", len(unknown))
                notes.append(sources.LINKS_NOTE.format(links=", ".join(unknown)))
            elif self._web_urls() and not sources.has_link(text):
                notes.append(sources.SOURCE_NOTE)
        return "\n\n".join(notes) or None

    def _final(self, status: RunEnd, text: str) -> RunResult:
        """A reply that failed its checks and was not put right by asking once more.

        Numbers from nowhere get the tools' own values after them. A claim that no done
        tool backs is never sent: the fixed "couldn't reply" text goes instead, with
        what was done (seen on 10 December 2026: "9:30 PM par yaad dila dunga" after
        ``set_reminder`` had failed, twice in a row).
        """
        done = {c.call.name for s in self._steps for c in s.calls if c.status == "done"}
        made_up = (self._read_outside() and bool(self._web_figures_from_nowhere(text))) or (
            not self._done_outcomes() and bool(self._amounts_without_tool(text))
        )
        if not claims.false_claims(text, done) and not made_up:
            return self._finished(status, self._sourced(self._corrected(text)), from_model=True)
        if made_up:
            # A figure about the world that no source gives is worse than no answer (seen
            # twice on 11 December: a diesel price in no source, after the rewrite too).
            logger.warning("A reply still had a figure from nowhere; a fixed text instead")
        else:
            logger.warning("The reply still claimed an action no tool did; a fixed text instead")
        unfinished = self._finished(status, "", from_model=False)
        text = with_report(
            fallback_text("model_failure", self._language), unfinished.reports, self._language
        )
        return dataclasses.replace(unfinished, text=text)

    def _amounts_without_tool(self, text: str) -> list[number_check.Value]:
        """The amounts of a reply that used no tool which the user and memory don't give."""
        unsupported = number_check.unsupported(text, [self._known_text])
        return [v for v in unsupported if v.kind == "amount"]

    def _web_figures_from_nowhere(self, text: str) -> list[number_check.Value]:
        """The amounts and figures of a web reply that no source gives (times and IDs
        are left to the usual check, which appends the tools' own values)."""
        sources_ = self._sources()
        wrong = [v for v in number_check.unsupported(text, sources_) if v.kind == "amount"]
        return wrong + number_check.unsupported_plain(text, sources_, wrong)

    def _can_ask_again(self) -> bool:
        return self._model_calls < self._limits.max_model_calls and self._time_left() > 0

    def _corrected(self, text: str) -> str:
        """A reply whose numbers stayed wrong, with the values the tools gave after it."""
        values = list(dict.fromkeys(v for o in self._done_outcomes() for v in o.checkable))
        if not values:
            return text
        return f"{text}\n\n({', '.join(values)})"

    # -- outside content (Phase 5) -------------------------------------------------------

    def _web_calls_so_far(self) -> int:
        """The run's web calls that were not refused, failed ones included."""
        return sum(
            1
            for s in self._steps
            for c in s.calls
            if c.status != "rejected" and self._untrusted(c.call.name)
        )

    def _untrusted(self, name: str) -> bool:
        tool = self._registry.get(name)
        return tool is not None and tool.untrusted_output

    def _tainted_before(self, call: JournalCall | None) -> bool:
        """Whether a web call (not refused) came before ``call``, or anywhere in the run
        when ``call`` is None. Worked out from the journal, so the same after a restart."""
        if self._outside_at_start:
            return True
        for step in self._steps:
            for c in step.calls:
                if call is not None and (c.step, c.position) >= (call.step, call.position):
                    return False
                if self._taints(c):
                    return True
        return False

    def _taints(self, c: JournalCall) -> bool:
        """A web call that was not refused, or a done call whose result says it holds
        outside text (Phase 7: a calendar invitation from someone else)."""
        if c.status != "rejected" and self._untrusted(c.call.name):
            return True
        return c.outcome is not None and c.outcome.status == "done" and _says_outside(c.outcome)

    def _web_outcomes(self) -> list[Outcome]:
        return [
            c.outcome
            for s in self._steps
            for c in s.calls
            if c.outcome is not None
            and c.outcome.status == "done"
            and (self._untrusted(c.call.name) or _says_outside(c.outcome))
        ]

    def _read_outside(self) -> bool:
        return self._outside_at_start or bool(self._web_outcomes())

    def _web_urls(self) -> list[str]:
        """The addresses the run's web results gave, in order."""
        found: list[str] = []
        for outcome in self._web_outcomes():
            output = outcome.for_model.get("output", {})
            for source in output.get("sources", []) if isinstance(output, dict) else []:
                if isinstance(source, dict) and isinstance(source.get("url"), str):
                    found.append(source["url"])
        return found

    def _allowed_urls(self) -> frozenset[str]:
        user = find_urls(f"{self._scope.user_text}\n{self._known_text}")
        return sources.normalized_set([*self._web_urls(), *user])

    def _run_view(self, call: JournalCall) -> RunView:
        return RunView(
            tainted=self._tainted_before(call),
            seen_urls=sources.normalized_set(self._web_urls()),
            user_urls=sources.normalized_set(find_urls(self._scope.user_text)),
        )

    def _sourced(self, text: str) -> str:
        """A reply after its one rewrite: links from nowhere taken out, and a source
        added if it used web results and names none."""
        if not self._read_outside():
            return text
        unknown = sources.unknown_links(text, self._allowed_urls())
        if unknown:
            logger.warning("Removed %s link(s) from nowhere from a reply", len(unknown))
            text = sources.without_links(text, unknown)
        urls = self._web_urls()
        if urls and not sources.has_link(text):
            text = sources.with_source(text, urls[0])
        return text

    # -- helpers -------------------------------------------------------------------------

    def _turns(self) -> list[Turn]:
        turns: list[Turn] = []
        for step in self._steps:
            turns.append(step.turn)
            turns.append(ToolResults(tuple(call.result() for call in step.calls)))
        return turns

    def _time_left(self) -> float:
        return self._limits.max_work_s - self._work_ms / 1000

    def _ms_since(self, started: float) -> int:
        return round((self._clock() - started) * 1000)

    def _log(self, call: JournalCall) -> None:
        """Name and status only: arguments and results may hold the user's words."""
        logger.info(
            "Tool %s (step %s, call %s): %s", call.call.name, call.step, call.position, call.status
        )


def _done(tool: Tool[Any], output: ToolOutput) -> Outcome:
    """A finished call's outcome, unless its result is too large for the prompt."""
    size = estimate_tokens(json.dumps(output.payload, ensure_ascii=False))
    if size > MAX_TOOL_RESULT_TOKENS:
        logger.error("Tool %s returned %s tokens, over the cap", tool.name, size)
        raise ToolRefused("result_too_large", f"{tool.name} returned too much to read.")
    return Outcome.done(output)


def _not_run_for_time() -> Outcome:
    return Outcome.error(
        "failed", "time_limit", "Not run: the time for this message ran out. Nothing was done."
    )


def _failure(tool: Tool[Any], exc: Exception, *, effect_possible: bool) -> Outcome:
    """The outcome of a call that raised. Only the error's type is logged."""
    if isinstance(exc, ToolRefused):  # the tool checked and did nothing
        return Outcome.error("failed", exc.code, exc.detail)
    if isinstance(exc, TimeoutError):
        code, detail = "timeout", f"{tool.name} took too long and was stopped."
    else:
        logger.error("Tool %s failed: %s", tool.name, type(exc).__name__)
        code, detail = "tool_error", f"{tool.name} failed."
    if effect_possible:
        return Outcome.error(
            "unknown", code, f"{detail} It may or may not have acted; do not try it again."
        )
    return Outcome.error("failed", code, f"{detail} Nothing was changed.")


def _says_outside(outcome: Outcome) -> bool:
    output = outcome.for_model.get("output")
    return isinstance(output, dict) and output.get("from_outside") is True
