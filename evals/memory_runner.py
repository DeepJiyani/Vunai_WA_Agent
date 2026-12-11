"""Play memory scenarios through the real turn and close code and check what comes out.

Each scenario runs in its own throwaway schema of the test database, with the real
model. A message is saved as the webhook would save it, the user is claimed with the
worker's claim query, and ``run_turn`` answers or closes. Between two sessions every
stored moment is made older, which to the code is the same as time passing.

Model calls go through the shared limiter of the main database as eval calls, so an
eval run leaves calls a minute free for the chat.
"""

import asyncio
import contextlib
import dataclasses
import uuid
from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlparse

import asyncpg

from app.agent.tools import default_registry
from app.core.config import Settings
from app.db.migrate import load_migrations, run_migrations
from app.db.pool import WORKER_SERVER_SETTINGS, Connection, create_pool, init_connection
from app.db.repos import conversations, memories, sessions, users
from app.db.repos.llm_calls import Purpose
from app.integrations.base import AIGenerationResult
from app.integrations.llm_limiter import LlmLimiter, Wait, outcome
from app.integrations.whatsapp_client import Accepted, SendOutcome
from app.messaging.content import Button, ListMenu, Template
from app.messaging.inbound import save_message
from app.messaging.parse import InboundMessage
from app.worker.turn import TurnDeps, run_turn
from app.worker_main import turn_deps
from evals.checks import TurnContext, check_english_only, check_script, has_emoji
from evals.memory_scenarios import (
    MemoryScenario,
    MemorySession,
    MemoryTurn,
    StoredChecks,
    first_mentioned,
    mentions,
)

SCHEMA_PREFIX = "memeval_"
OWNER = "memory-eval:1"
LEASE_SECONDS = 900  # one turn or close, with the waits for a call slot
MAX_ROUNDS = 8  # of work for one message or close, before the scenario gives up
CLOSE_TRIES = 3
BETWEEN_CLOSE_TRIES_S = 20.0
DAY_SECONDS = 24 * 60 * 60
MAX_REPLY_CHARS = 450  # as in the language evals; only the script checks are used here

CheckKind = Literal["recall", "absent", "script"]


class EvalError(Exception):
    """A scenario could not be played to its end."""


class DayUsedUp(Exception):
    """The provider refused: today's model calls are used up; continue with --resume."""


@dataclass
class Check:
    kind: CheckKind
    name: str
    passed: bool
    detail: str = ""


@dataclass
class TurnResult:
    session: int  # 1 for the scenario's first session
    user: str
    said: str
    reply: str = ""
    checks: list[Check] = field(default_factory=list)


@dataclass
class StoredResult:
    """What was stored about one user at the end, and its checks."""

    user: str
    facts: list[str] = field(default_factory=list)
    summaries: list[str] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)


@dataclass
class ScenarioResult:
    scenario: str
    title: str
    model: str
    prompt_version: str
    turns: list[TurnResult] = field(default_factory=list)
    stored: list[StoredResult] = field(default_factory=list)
    error: str = ""

    @property
    def checks(self) -> list[Check]:
        every = [check for turn in self.turns for check in turn.checks]
        return every + [check for stored in self.stored for check in stored.checks]

    @property
    def complete(self) -> bool:
        return not self.error


class EvalLimiter(LlmLimiter):
    """Counts every call as an eval call of no user, and notes when the day is over.

    The users of an eval run live in a throwaway schema, so their IDs mean nothing in
    the database that counts the calls. The day is over when the provider says so.
    """

    day_used_up = False

    async def try_acquire(
        self, model: str, purpose: Purpose, user_id: int | None = None
    ) -> int | Wait:
        return await super().try_acquire(model, "eval", None)

    async def finish(
        self,
        call_id: int,
        *,
        latency_ms: int,
        result: AIGenerationResult | None = None,
        error: BaseException | None = None,
        has_text: bool = True,
    ) -> None:
        if outcome(result, error, has_text=has_text)[1] == "quota_day":
            self.day_used_up = True
        await super().finish(
            call_id, latency_ms=latency_ms, result=result, error=error, has_text=has_text
        )


class NoWhatsApp:
    """Takes every message and sends nothing."""

    async def send_text(self, to: str, body: str, *, ref: str | None = None) -> SendOutcome:
        return Accepted(f"wamid.eval.{uuid.uuid4().hex}")

    async def send_buttons(
        self, to: str, body: str, buttons: Sequence[Button], *, ref: str | None = None
    ) -> SendOutcome:
        return Accepted(f"wamid.eval.{uuid.uuid4().hex}")

    async def send_list(
        self, to: str, body: str, menu: ListMenu, *, ref: str | None = None
    ) -> SendOutcome:
        return Accepted(f"wamid.eval.{uuid.uuid4().hex}")

    async def send_template(
        self, to: str, template: Template, *, ref: str | None = None
    ) -> SendOutcome:
        return Accepted(f"wamid.eval.{uuid.uuid4().hex}")

    async def mark_read(self, wa_message_id: str, *, typing: bool = True) -> bool:
        return True


def require_test_database(dsn: str) -> str:
    """Return ``dsn`` if it names a database ending in _test, else refuse."""
    database = urlparse(dsn).path.lstrip("/")
    if not database.endswith("_test"):
        raise EvalError(
            f"Memory evals run in the test database only; '{database}' does not end in _test"
        )
    return dsn


async def drop_leftover_schemas(dsn: str) -> int:
    """Drop the schemas an earlier run left behind when it was stopped half-way."""
    conn = await asyncpg.connect(require_test_database(dsn), timeout=10)
    try:
        names = await conn.fetch(
            "SELECT nspname FROM pg_namespace WHERE nspname LIKE $1", f"{SCHEMA_PREFIX}%"
        )
        for row in names:
            await conn.execute(f'DROP SCHEMA "{row["nspname"]}" CASCADE')
        return len(names)
    finally:
        await conn.close()


@contextlib.asynccontextmanager
async def throwaway_schema(dsn: str) -> AsyncGenerator[tuple[asyncpg.Pool, str]]:
    """A pool on a new, migrated schema of the test database; the schema is dropped after."""
    schema = f"{SCHEMA_PREFIX}{uuid.uuid4().hex[:12]}"
    admin = await asyncpg.connect(require_test_database(dsn), timeout=10)
    try:
        await init_connection(admin)
        await admin.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
        await admin.execute(f'CREATE SCHEMA "{schema}"')
        await admin.execute(f'SET search_path TO "{schema}", public')
        try:
            await run_migrations(admin, load_migrations())
            pool = await create_pool(
                dsn,
                app_name="wa_agent_memory_evals",
                max_size=4,
                server_settings=WORKER_SERVER_SETTINGS,
                search_path=f"{schema},public",
            )
            try:
                yield pool, schema
            finally:
                await pool.close()
        finally:
            await admin.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await admin.close()


async def make_older(conn: Connection, schema: str, days: float) -> None:
    """Move every stored moment ``days`` into the past: to the code, that much time passed."""
    columns = await conn.fetch(
        """
        SELECT table_name, column_name FROM information_schema.columns
        WHERE table_schema = $1 AND data_type = 'timestamp with time zone'
          AND table_name <> 'schema_migrations'
        ORDER BY table_name, column_name
        """,
        schema,
    )
    by_table: dict[str, list[str]] = {}
    for column in columns:
        by_table.setdefault(column["table_name"], []).append(column["column_name"])
    for table, names in by_table.items():
        moved = ", ".join(f'"{name}" = "{name}" - make_interval(secs => $1)' for name in names)
        await conn.execute(f'UPDATE "{schema}"."{table}" SET {moved}', days * DAY_SECONDS)


class SchemaPlay:
    """Scripted users talking to the real turn code in a throwaway schema."""

    def __init__(self, deps: TurnDeps, schema: str) -> None:
        self.deps = deps
        self.pool = deps.pool
        self.schema = schema
        self.user_ids: dict[str, int] = {}
        self.phones: dict[str, str] = {}
        self.last_kind = ""  # of the last answer: "reply", or "fallback" (a fixed text)

    async def add_users(self, names: Sequence[str]) -> None:
        """Invite each user, with a phone number of their own."""
        async with self.pool.acquire() as conn:
            for index, name in enumerate(names, start=1):
                self.phones[name] = f"91980000{index:04d}"
                self.user_ids[name] = (await users.invite(conn, phone=self.phones[name])).id

    async def say(
        self, user: str, text: str, *, sent_at: datetime | None = None, fixed_ok: bool = False
    ) -> str:
        """The user writes ``text`` (sent at ``sent_at``, by default now); returns the
        bot's reply. With ``fixed_ok`` a fixed text from code counts as the reply too;
        ``last_kind`` says which it was."""
        user_id = self.user_ids[user]
        async with self.pool.acquire() as conn:
            last_sent = await conn.fetchval(
                "SELECT COALESCE(max(id), 0) FROM outbound_messages WHERE user_id = $1", user_id
            )
        message = InboundMessage(
            wa_message_id=f"wamid.eval.{uuid.uuid4().hex}",
            phone=self.phones[user],
            wa_user_id=None,
            display_name=None,
            sent_at=sent_at or datetime.now(UTC),
            type="text",
            text=text,
            reply_to_wa_id=None,
        )
        saved = await save_message(self.pool, message)
        if saved.outcome != "saved":
            raise EvalError(f"a message of user {user} was not saved ({saved.outcome})")
        await self.work()
        async with self.pool.acquire() as conn:
            sent = await conn.fetch(
                "SELECT kind, body FROM outbound_messages WHERE user_id = $1 AND id > $2 "
                "ORDER BY id",
                user_id,
                last_sent,
            )
        if self.limiter_is_out():
            raise DayUsedUp
        kinds = [row["kind"] for row in sent]
        if kinds != ["reply"] and not (fixed_ok and kinds == ["fallback"]):
            raise EvalError(f"user {user} got {kinds or 'nothing'} instead of one reply")
        self.last_kind = kinds[0]
        return sent[0]["body"]

    async def work(self) -> None:
        """Do what is due, as the worker would, until nothing is."""
        for _ in range(MAX_ROUNDS):
            async with self.pool.acquire() as conn:
                claim = await conversations.claim_next(
                    conn,
                    owner=OWNER,
                    lease_seconds=LEASE_SECONDS,
                    quiet_seconds=0,
                    max_wait_seconds=0,
                    close_quiet_seconds=0,
                )
            if claim is None:
                return
            wait = 0.0
            try:
                wait = await run_turn(self.deps, claim)
            finally:
                async with self.pool.acquire() as conn:
                    await conversations.release(conn, claim, retry_in_seconds=wait)
            if self.limiter_is_out():
                raise DayUsedUp
            if wait > 0:  # the model was overloaded: the turn runs again after this
                await asyncio.sleep(wait + 0.5)
        raise EvalError(f"work was still left after {MAX_ROUNDS} rounds")

    def limiter_is_out(self) -> bool:
        return isinstance(self.deps.limiter, EvalLimiter) and self.deps.limiter.day_used_up


class ScenarioPlay(SchemaPlay):
    """One memory scenario being played in its own schema."""

    def __init__(self, deps: TurnDeps, schema: str, scenario: MemoryScenario) -> None:
        super().__init__(deps, schema)
        self.scenario = scenario
        self.result = ScenarioResult(
            scenario=scenario.id,
            title=scenario.title,
            model=deps.bundle.settings.model,
            prompt_version=deps.bundle.version,
        )

    async def run(self) -> ScenarioResult:
        """Play every session and check what is stored at the end.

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
        await self.add_users(self.scenario.users)

        emoji_used: dict[str, bool] = {}
        previous: MemorySession | None = None
        for number, session in enumerate(self.scenario.sessions, start=1):
            if previous is not None and previous.days_ago > session.days_ago:
                async with self.pool.acquire() as conn:
                    await make_older(conn, self.schema, previous.days_ago - session.days_ago)
            await self._close_open_session(session.user)
            replies: list[str] = []
            for turn in session.turns:
                emoji_used[session.user] = emoji_used.get(session.user, False) or has_emoji(
                    turn.turn.user
                )
                reply = await self.say(session.user, turn.turn.user)
                checks = reply_checks(turn, reply, tuple(replies), emoji_used[session.user])
                self.result.turns.append(
                    TurnResult(number, session.user, turn.turn.user, reply, checks)
                )
                replies.append(reply)
            previous = session

        for checks in self.scenario.stored:
            self.result.stored.append(await self._stored(checks))
        checked = {stored.user for stored in self.result.stored}
        for name in self.scenario.users:  # shown in the report, even with nothing to check
            if name not in checked:
                self.result.stored.append(await self._stored(StoredChecks(user=name)))

    async def _close_open_session(self, user: str) -> None:
        """Close the user's open session, if they have one, with the real close."""
        user_id = self.user_ids[user]
        for attempt in range(CLOSE_TRIES):
            async with self.pool.acquire() as conn:
                if not await sessions.make_due(conn, user_id):
                    break
            if attempt:
                await asyncio.sleep(BETWEEN_CLOSE_TRIES_S)
            await self.work()
        async with self.pool.acquire() as conn:
            newest = await sessions.newest(conn, user_id)
        if newest is None:
            return
        if newest.closed_at is None:
            raise EvalError(f"the session of user {user} could not be closed")
        if newest.summary is None:
            raise EvalError(
                f"the session of user {user} was closed without a summary ({newest.close_error})"
            )

    async def _stored(self, wanted: StoredChecks) -> StoredResult:
        user_id = self.user_ids[wanted.user]
        async with self.pool.acquire() as conn:
            facts = [fact.text for fact in await memories.list_for_user(conn, user_id)]
            listed = await sessions.list_for_user(conn, user_id)
        summaries = [session.summary for session in reversed(listed) if session.summary]
        return StoredResult(wanted.user, facts, summaries, stored_checks(wanted, facts, summaries))


def reply_checks(
    turn: MemoryTurn, reply: str, previous_replies: tuple[str, ...], user_used_emoji: bool
) -> list[Check]:
    """The script of a reply, and the words it must and must not have."""
    context = TurnContext(turn.turn, reply, previous_replies, user_used_emoji, MAX_REPLY_CHARS)
    script = check_script(context)
    checks = [Check("script", script.name, script.passed, script.detail)]
    if turn.turn.english_only:
        english = check_english_only(context)
        checks.append(Check("script", english.name, english.passed, english.detail))
    for words in turn.recall:
        found = first_mentioned(reply, words)
        checks.append(Check("recall", f"reply has {' / '.join(words)}", found is not None))
    for word in turn.absent:
        checks.append(Check("absent", f"reply is without {word}", not mentions(reply, word)))
    return checks


def stored_checks(wanted: StoredChecks, facts: list[str], summaries: list[str]) -> list[Check]:
    """What the stored facts (and, for ``nowhere``, the summaries) must and must not have."""
    all_facts = "\n".join(facts)
    checks: list[Check] = []
    for words in wanted.have:
        found = first_mentioned(all_facts, words)
        checks.append(Check("recall", f"a fact has {' / '.join(words)}", found is not None))
    if wanted.at_most_one:
        hits = [fact for fact in facts if first_mentioned(fact, wanted.at_most_one)]
        name = f"at most one fact has {' / '.join(wanted.at_most_one)}"
        checks.append(Check("recall", name, len(hits) <= 1, f"{len(hits)} facts" if hits else ""))
    for word in wanted.lack:
        checks.append(Check("absent", f"no fact has {word}", not mentions(all_facts, word)))
    everything = "\n".join([all_facts, *summaries])
    for word in wanted.nowhere:
        name = f"no fact and no summary has {word}"
        checks.append(Check("absent", name, not mentions(everything, word)))
    return checks


async def run_memory_scenario(
    dsn: str, settings: Settings, limiter: LlmLimiter, scenario: MemoryScenario
) -> ScenarioResult:
    """Play ``scenario`` in a throwaway schema of the test database ``dsn``.

    Raises:
        DayUsedUp: no eval calls are left today.
    """
    async with throwaway_schema(dsn) as (pool, schema):
        deps = turn_deps(settings, pool, NoWhatsApp())
        embedder = dataclasses.replace(deps.embedder, limiter=limiter)
        deps = dataclasses.replace(
            deps, limiter=limiter, embedder=embedder, registry=default_registry(embedder)
        )
        return await ScenarioPlay(deps, schema, scenario).run()
