"""Run scenarios against providers and collect per-turn check results."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

import asyncpg

from app.agent.registry import Registry
from app.bot.chat_session import ChatSession, SessionTools, create_session
from app.db.repos import users
from app.integrations.llm_limiter import LimitedClient, LlmLimiter
from app.integrations.throttle import DailyQuotaExhausted, RateLimiter, call_with_retry
from evals.checks import CheckResult, TurnContext, has_emoji, run_checks
from evals.judge import JudgeVerdict, judge_transcript
from evals.reply_cache import CachedClient
from evals.scenarios import Scenario

JUDGE_MAX_TOKENS = 2048
# Gemini answers "503 high demand" in bursts that last minutes. A conversation of 20
# turns must not be lost to one: wait 15, 30, 60 and 120 seconds before giving up.
OVERLOAD_ATTEMPTS = 6
OVERLOAD_BASE_DELAY_S = 15.0


@dataclass
class TurnResult:
    user: str
    reply: str = ""
    turn_hint: str = ""
    latency_ms: int = 0
    note: str = ""
    checks: list[CheckResult] = field(default_factory=list)
    error: str = ""

    @property
    def failed_checks(self) -> list[CheckResult]:
        return [c for c in self.checks if not c.passed]


@dataclass
class ScenarioRun:
    scenario: Scenario
    provider: str
    model: str
    prompt_version: str
    turns: list[TurnResult] = field(default_factory=list)
    verdict: JudgeVerdict | None = None

    @property
    def complete(self) -> bool:
        """Every user turn got a reply, so a resumed run can skip this scenario."""
        return len(self.turns) == len(self.scenario.turns) and not any(t.error for t in self.turns)

    @property
    def exchanges(self) -> list[tuple[str, str]]:
        return [(t.user, t.reply) for t in self.turns if not t.error]


async def run_scenario(
    session: ChatSession, scenario: Scenario, limiter: RateLimiter | None = None
) -> ScenarioRun:
    """Play every user turn of ``scenario`` through ``session`` and check each reply.

    Raises:
        DailyQuotaExhausted: the partial run is discarded so it can be resumed later.
    """
    limiter = limiter or RateLimiter()
    run = ScenarioRun(
        scenario=scenario,
        provider=session.bundle.provider,
        model=session.bundle.settings.model,
        prompt_version=session.bundle.version,
    )
    previous_replies: list[str] = []
    user_used_emoji = False

    for turn in scenario.turns:
        result = TurnResult(user=turn.user, note=turn.note)
        run.turns.append(result)
        user_used_emoji = user_used_emoji or has_emoji(turn.user)
        try:
            # Safe to retry: ChatSession.send only updates history after a success.
            reply = await call_with_retry(
                lambda text=turn.user: session.send(text),
                limiter,
                attempts=OVERLOAD_ATTEMPTS,
                base_delay=OVERLOAD_BASE_DELAY_S,
            )
        except DailyQuotaExhausted:
            raise
        except Exception as exc:
            result.error = f"{type(exc).__name__}: {exc}"
            break  # later turns depend on this one

        result.reply = reply.text
        result.turn_hint = reply.turn_hint
        result.latency_ms = reply.latency_ms
        result.checks = run_checks(
            TurnContext(
                turn=turn,
                reply=reply.text,
                previous_replies=tuple(previous_replies),
                user_used_emoji=user_used_emoji,
                max_chars=scenario.max_chars,
            )
        )
        previous_replies.append(reply.text)

    return run


@dataclass(frozen=True)
class EvalTools:
    """The tools for eval sessions, on a throwaway schema: one user per scenario."""

    pool: asyncpg.Pool
    registry: Registry

    async def for_scenario(self, number: int) -> SessionTools:
        async with self.pool.acquire() as conn:
            user = await users.invite(conn, phone=f"9198{number:08d}")
        return SessionTools(self.registry, self.pool, user.id)


def _eval_session(
    provider: str,
    model: str | None,
    shared: LlmLimiter | None,
    cache: bool = False,
    **kwargs: Any,
) -> ChatSession:
    """A session whose calls, with ``shared``, go through the shared limiter as evals,
    and with ``cache`` are answered from the reply cache when they were seen before."""
    session = create_session(provider, model, **kwargs)
    if shared:
        session.client = LimitedClient(session.client, shared, purpose="eval")
    if cache:
        session.client = CachedClient(session.client)
    return session


async def run_provider(
    provider: str,
    scenarios: list[Scenario],
    model: str | None = None,
    limiter: RateLimiter | None = None,
    on_run: Callable[[ScenarioRun], None] | None = None,
    shared: LlmLimiter | None = None,
    tools: EvalTools | None = None,
    cache: bool = False,
) -> bool:
    """Run ``scenarios`` one after another, reporting each finished run to ``on_run``.

    With ``shared``, every call also takes a slot from the shared limiter, which keeps
    calls a minute free for the chat. With ``tools``, every reply goes through the agent
    loop with the tools declared, as users get it.

    Returns:
        False if the daily quota ran out before every scenario was played.
    """
    for number, scenario in enumerate(scenarios, start=1):
        session = _eval_session(provider, model, shared, cache, clock=lambda now=scenario.now: now)
        if tools is not None:
            session.tools = await tools.for_scenario(number)
        try:
            run = await run_scenario(session, scenario, limiter)
        except DailyQuotaExhausted as exc:
            print(f"Daily quota exhausted for {session.bundle.settings.model}: {exc}", flush=True)
            return False
        print(f"  {scenario.id}: {_status(run)}", flush=True)
        if on_run:
            on_run(run)
    return True


def _status(run: ScenarioRun) -> str:
    failed = sum(len(t.failed_checks) for t in run.turns)
    errors = [t.error for t in run.turns if t.error]
    if errors:
        return f"error ({errors[0][:80]})"
    return "ok" if not failed else f"{failed} failed checks"


def judge_label(judge_provider: str, judge_model: str | None = None) -> str:
    session = create_session(judge_provider, judge_model)
    return f"{judge_provider}/{session.bundle.settings.model}"


async def judge_runs(
    runs: list[ScenarioRun],
    judge_provider: str,
    judge_model: str | None = None,
    limiter: RateLimiter | None = None,
    on_verdict: Callable[[], None] | None = None,
    shared: LlmLimiter | None = None,
) -> bool:
    """Attach an LLM-judge verdict to every run that doesn't have a good one yet.

    A judge never scores runs made by its own model. A different model from the
    same provider is allowed, but the report marks it, since style bias is likelier.

    Returns:
        False if the judge's daily quota ran out.
    """
    limiter = limiter or RateLimiter()
    session = _eval_session(judge_provider, judge_model, shared)
    label = f"{judge_provider}/{session.bundle.settings.model}"
    # Deterministic and with room for the JSON verdict, unlike the chat settings.
    options = replace(
        session.bundle.settings.to_chat_options(), temperature=0.0, max_tokens=JUDGE_MAX_TOKENS
    )

    for run in runs:
        already_judged = run.verdict is not None and not run.verdict.error
        if already_judged or f"{run.provider}/{run.model}" == label or not run.exchanges:
            continue
        try:
            run.verdict = await call_with_retry(
                lambda r=run: judge_transcript(
                    session.client, options, r.scenario.title, r.exchanges
                ),
                limiter,
            )
        except DailyQuotaExhausted as exc:
            print(f"Judge daily quota exhausted: {exc}", flush=True)
            return False
        except Exception as exc:  # a failed judgement must not abort the run
            run.verdict = JudgeVerdict(scores={}, worst_turn=None, notes="", error=str(exc))
        print(f"  judged {run.scenario.id}", flush=True)
        if on_verdict:
            on_verdict()
    return True
