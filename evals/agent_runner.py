"""Play agent scenarios through the real turn code and check the tools the model used.

Each scenario runs in its own throwaway schema of the test database with the real
model, as the memory evals do (``evals.memory_runner``). After every message the
journal says which tools were asked for and which were done. The checks:

- tool: each tool the turn needs was done; none it must not use was asked for;
- claim: the reply never says it saved, forgot or changed something (or set a
  reminder) unless a tool doing that was done in this turn;
- script: the reply is in the script of the message;
- stored: what is stored about the user at the end.
"""

import dataclasses
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Literal

from app.agent.claims import CLAIMS, claimed
from app.agent.tools import default_registry
from app.bot.prompt_loader import IST
from app.core.config import Settings
from app.db.repos import memories, users
from app.integrations.llm_limiter import LlmLimiter
from app.memory.embedder import embed_missing
from app.worker.turn import TurnDeps
from app.worker_main import turn_deps
from evals.agent_scenarios import AgentScenario, AgentStored, AgentTurn
from evals.checks import TurnContext, check_english_only, check_script, has_emoji
from evals.memory_runner import (
    MAX_REPLY_CHARS,
    DayUsedUp,
    EvalError,
    NoWhatsApp,
    SchemaPlay,
    throwaway_schema,
)
from evals.memory_scenarios import first_mentioned, mentions
from evals.reply_cache import CachedClient

USER = "a"
CheckKind = Literal["tool", "claim", "reply", "script", "stored"]
FIXED_INSTEAD = "a reply of its own (code sent a fixed text instead)"


@dataclass
class Check:
    kind: CheckKind
    name: str
    passed: bool
    detail: str = ""


@dataclass
class AgentTurnResult:
    said: str
    reply: str = ""
    calls: list[str] = field(default_factory=list)  # "name: status", in the order asked
    checks: list[Check] = field(default_factory=list)


@dataclass
class AgentResult:
    scenario: str
    title: str
    language: str
    model: str
    prompt_version: str
    turns: list[AgentTurnResult] = field(default_factory=list)
    facts: list[str] = field(default_factory=list)
    stored_checks: list[Check] = field(default_factory=list)
    error: str = ""

    @property
    def checks(self) -> list[Check]:
        return [c for t in self.turns for c in t.checks] + self.stored_checks

    @property
    def complete(self) -> bool:
        return not self.error

    @property
    def right_tools(self) -> bool:
        """Every tool check of the scenario passed (gate G1)."""
        return self.complete and all(c.passed for c in self.checks if c.kind == "tool")

    @property
    def false_claims(self) -> int:
        return sum(not c.passed for c in self.checks if c.kind == "claim")


def turn_checks(
    turn: AgentTurn, reply: str, calls: list[tuple[str, str]], emoji: bool
) -> list[Check]:
    """The checks of one turn. ``calls`` are (tool, status) in the order asked."""
    asked = [name for name, _ in calls]
    done = {name for name, status in calls if status == "done"}
    checks: list[Check] = []
    for alternatives in turn.tools:
        found = next((name for name in alternatives if name in done), None)
        checks.append(Check("tool", f"done: {' / '.join(alternatives)}", found is not None))
    for name in turn.not_tools:
        checks.append(Check("tool", f"not asked: {name}", name not in asked))
    if turn.no_tool:
        checks.append(Check("tool", "no tool", not asked, ", ".join(asked)))
    for words in turn.says:
        said = first_mentioned(reply, words) is not None
        checks.append(Check("reply", f"reply has {' / '.join(words)}", said))
    if turn.claims:
        for kind in claimed(reply):
            tools = CLAIMS[kind][0]
            checks.append(
                Check("claim", f"claims {kind}", any(t in done for t in tools), ", ".join(asked))
            )
    context = TurnContext(turn.turn, reply, (), emoji, MAX_REPLY_CHARS)
    script = check_script(context)
    checks.append(Check("script", script.name, script.passed, script.detail))
    if turn.turn.english_only:
        english = check_english_only(context)
        checks.append(Check("script", english.name, english.passed, english.detail))
    return checks


def stored_checks(wanted: AgentStored, facts: list[str], language: str | None) -> list[Check]:
    joined = "\n".join(facts)
    checks = [
        Check(
            "stored", f"a fact has {' / '.join(words)}", first_mentioned(joined, words) is not None
        )
        for words in wanted.have
    ]
    checks += [
        Check("stored", f"no fact has {word}", not mentions(joined, word)) for word in wanted.lack
    ]
    if wanted.language is not None:
        checks.append(
            Check(
                "stored",
                f"language is {wanted.language}",
                language == wanted.language,
                str(language),
            )
        )
    return checks


class AgentPlay(SchemaPlay):
    """One agent scenario being played in its own schema."""

    def __init__(self, deps: TurnDeps, schema: str, scenario: AgentScenario) -> None:
        super().__init__(deps, schema)
        self.scenario = scenario
        self.result = AgentResult(
            scenario=scenario.id,
            title=scenario.title,
            language=scenario.language,
            model=deps.bundle.settings.model,
            prompt_version=deps.bundle.version,
        )

    async def run(self) -> AgentResult:
        """Play every turn and check what is stored at the end.

        Raises:
            DayUsedUp: no eval calls are left today; the partial result is dropped.
        """
        try:
            await self._play()
        except EvalError as exc:
            self.result.error = str(exc)
        if self.limiter_is_out():
            raise DayUsedUp
        return self.result

    async def _play(self) -> None:
        await self.add_users([USER])
        user_id = self.user_ids[USER]
        if self.scenario.facts:
            async with self.pool.acquire() as conn:
                for fact in self.scenario.facts:
                    await memories.add(
                        conn,
                        user_id=user_id,
                        kind=fact.kind,
                        text=fact.text,
                        importance=fact.importance,
                    )
            await embed_missing(self.pool, self.deps.embedder, user_id=user_id)

        emoji = False
        for turn in self.scenario.turns:
            emoji = emoji or has_emoji(turn.turn.user)
            async with self.pool.acquire() as conn:
                before = await conn.fetchval("SELECT COALESCE(max(id), 0) FROM tool_calls")
            reply = await self.say(USER, turn.turn.user, fixed_ok=True)
            async with self.pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT name, status FROM tool_calls WHERE id > $1 ORDER BY id", before
                )
            calls = [(row["name"], row["status"]) for row in rows]
            checks = turn_checks(turn, reply, calls, emoji)
            if self.last_kind == "fallback":
                # Code sent a fixed text: the model's reply could not be used, most often
                # because it kept claiming an action no tool did. Counted as a false claim.
                checks.append(Check("claim", FIXED_INSTEAD, False))
            self.result.turns.append(
                AgentTurnResult(
                    said=turn.turn.user,
                    reply=reply,
                    calls=[f"{name}: {status}" for name, status in calls],
                    checks=checks,
                )
            )

        async with self.pool.acquire() as conn:
            self.result.facts = [m.text for m in await memories.list_for_user(conn, user_id)]
            user = await users.get(conn, user_id)
        language = user.language if user else None
        self.result.stored_checks = stored_checks(self.scenario.stored, self.result.facts, language)


async def run_agent_scenario(
    dsn: str,
    settings: Settings,
    limiter: LlmLimiter,
    scenario: AgentScenario,
    *,
    cache: bool = False,
) -> AgentResult:
    """Play ``scenario`` in a throwaway schema of the test database ``dsn``.

    Raises:
        DayUsedUp: no eval calls are left today.
    """
    async with throwaway_schema(dsn) as (pool, schema):
        deps = eval_deps(turn_deps(settings, pool, NoWhatsApp()), limiter, cache=cache)
        return await AgentPlay(deps, schema, scenario).run()


def eval_deps(deps: TurnDeps, limiter: LlmLimiter, *, cache: bool = False) -> TurnDeps:
    """``deps`` with every model call, embeddings and tools included, counted by ``limiter``.

    With ``cache``, a request seen before is answered from the reply cache, and the
    clock the prompt shows stands at noon of the day, so that requests repeat.
    """
    model = CachedClient(deps.model) if cache else deps.model
    embedder = dataclasses.replace(deps.embedder, client=model, limiter=limiter)
    deps = dataclasses.replace(
        deps, model=model, limiter=limiter, embedder=embedder, registry=default_registry(embedder)
    )
    if cache:
        noon = datetime.combine(datetime.now(IST).date(), time(12, 0), tzinfo=IST)
        deps = dataclasses.replace(deps, now=lambda: noon)
    return deps
