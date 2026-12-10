"""Soak test of the reminders: gate G1 of Phase 4 (24 hours), and the 72-hour run of
Phase 5's gate, which also covers the 3-day silence rule.

Usage (from its own worktree, so work in the main folder never changes the code under
test; see docs/runbook.md, "The reminder soak"):
    python -m scripts.soak_reminders --hours 72 --check-at 24

What it does:
- Makes a schema of its own in the test database, with 6 users and 50 reminders: 30
  one-off spread over the first check's span, 10 daily, 5 every 2 hours and 5 every 30
  minutes. Users 0 to 3 wrote just now; users 4 and 5 wrote 25 hours ago, so their
  window is closed (templates) and they reach 3 days of silence after about 47 hours.
- Runs the real worker (``python -m app.worker_main``) against a stand-in Meta server
  on a local port and the fake model: no message reaches any phone, no model quota.
- Kills the worker once (``--kill-at``) and starts it again after ``--down-minutes``.
- Answers Yes to every "keep getting it?" question of user 4, a minute after it came;
  user 5 never answers, so their repeating reminders must stop 12 hours after asking.
- At ``--check-at`` hours and at the end, waits for a quiet moment and compares what
  should have fired with what did and with what the stand-in Meta received: none
  missing, none twice. Writes ``report.md`` and ``progress.log`` in ``--out``.
- Asks Windows to keep the PC awake while it runs (for this process only).

The schema is dropped at the end if every check passed, and kept for a look if not.
"""

import argparse
import asyncio
import ctypes
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import asyncpg

from app.core.config import get_settings
from app.db.migrate import load_migrations, run_migrations
from app.db.pool import WORKER_SERVER_SETTINGS, create_pool, init_connection
from app.db.repos import reminders, users
from app.messaging.inbound import save_message
from app.messaging.parse import InboundMessage
from app.reminders.firing import schedule_occurrence
from app.reminders.schedule import Repeat, next_after, to_local
from evals.memory_runner import require_test_database
from scripts._console import use_utf8_console
from tests.support.fake_meta import FakeMeta

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PREFIX = "soak_"
TIMEZONE = "Asia/Kolkata"
CHECK_TEMPLATE = "reminder_check_v1"
USERS = 6
CLOSED_USERS = (4, 5)  # wrote 25 hours before the start
YES_USER = 4  # answers Yes to every question
CLOSED_AGO = timedelta(hours=25)
SILENCE = timedelta(days=3)
ANSWER_TIME = timedelta(hours=12)
ANSWER_AFTER = timedelta(minutes=1)
FUZZ = timedelta(minutes=2)  # around a boundary, either outcome is right
TICK_S = 15.0
PROGRESS_EVERY = timedelta(minutes=10)
QUIET_TIMEOUT_S = 900.0
NUMBER = re.compile(r"Soak (\d{2})")
QUESTION = re.compile(r"chk:(\d+):yes")
REMINDER_JOBS = ("reminder", "reminder_answer")


# --- The plan -------------------------------------------------------------------------


@dataclass(frozen=True)
class Planned:
    number: int
    user: int
    repeat: Repeat
    first: datetime  # UTC, whole minutes

    @property
    def text(self) -> str:
        return f"Soak {self.number:02d} ({self.repeat.kind})"


def plan(start: datetime, span: timedelta) -> list[Planned]:
    """The 50 reminders, their first occurrences within ``span`` after ``start``."""
    base = start.replace(second=0, microsecond=0) + timedelta(minutes=3)

    def at(fraction: float) -> datetime:
        return (base + span * fraction).replace(second=0, microsecond=0)

    rules: list[tuple[Repeat, datetime]] = []
    rules += [(Repeat(), at((i + 1) / 31)) for i in range(30)]
    rules += [(Repeat("daily"), at((i + 1) / 11)) for i in range(10)]
    rules += [
        (Repeat("every_n_minutes", 120), base + timedelta(minutes=7 * i + 2)) for i in range(5)
    ]
    rules += [
        (Repeat("every_n_minutes", 30), base + timedelta(minutes=5 * i + 4)) for i in range(5)
    ]
    return [Planned(n, n % USERS, repeat, first) for n, (repeat, first) in enumerate(rules)]


@dataclass(frozen=True)
class Expected:
    dues: list[datetime]  # every occurrence that should exist up to the cutoff
    asked: datetime | None = None  # the one that asks whether to go on, if any
    stops_at: datetime | None = None  # no answer: when it stops
    boundaries: tuple[datetime, ...] = ()  # near these, either outcome is right


def expected(
    item: Planned,
    created: datetime,
    messages: list[datetime],
    presses: list[datetime],
    cutoff: datetime,
) -> Expected:
    """What should have fired of one reminder up to ``cutoff``.

    ``messages`` are the user's message times (presses included), ``presses`` the times
    this reminder's questions were answered Yes. As the code does: a repeat whose user
    has been silent for 3 days asks instead; nothing fires while it waits; Yes goes on
    from the next occurrence after the answer; no answer stops it 12 hours later.
    """
    first_local = to_local(item.first, TIMEZONE)
    dues: list[datetime] = []
    boundaries: list[datetime] = [cutoff]
    due = next_after(first_local, item.repeat, TIMEZONE, item.first - timedelta(seconds=1))
    while due is not None and due <= cutoff:
        last = max([created, *(m for m in messages if m <= due)])
        boundaries.append(last + SILENCE)
        if item.repeat.repeats and due - last >= SILENCE:
            dues.append(due)
            answer = next((p for p in sorted(presses) if p >= due), None)
            if answer is None:
                return Expected(dues, due, due + ANSWER_TIME, tuple(boundaries))
            boundaries.append(answer)
            due = next_after(first_local, item.repeat, TIMEZONE, answer)
            continue
        dues.append(due)
        due = next_after(first_local, item.repeat, TIMEZONE, due)
    return Expected(dues, None, None, tuple(boundaries))


def near(moment: datetime, boundaries: tuple[datetime, ...]) -> bool:
    return any(abs(moment - b) <= FUZZ for b in boundaries)


# --- The stand-in Meta and the worker --------------------------------------------------


class LoggedMeta(FakeMeta):
    """The stand-in Meta server, which also writes every message it accepts to a file."""

    def __init__(self, log: Path) -> None:
        super().__init__()
        self._log = log

    def _record(self, body: dict[str, Any]) -> dict[str, Any]:
        answer = super()._record(body)
        with self._log.open("a", encoding="utf-8") as file:
            file.write(json.dumps({"at": datetime.now(UTC).isoformat(), **body}) + "\n")
        return answer


def number_of(message: dict[str, Any]) -> int | None:
    found = NUMBER.search(json.dumps(message, ensure_ascii=False))
    return int(found.group(1)) if found else None


class Worker:
    def __init__(self, database_url: str, meta_url: str, log: Path) -> None:
        self.database_url = database_url
        self.meta_url = meta_url
        self.log = log
        self.process: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        env = {
            **os.environ,
            "ENVIRONMENT": "development",
            "DATABASE_URL": self.database_url,
            "LLM_PROVIDER": "fake",
            "FAKE_LLM_SCRIPT": "",
            "WHATSAPP_DRY_RUN": "false",
            "META_GRAPH_BASE_URL": self.meta_url,
            "META_ACCESS_TOKEN": "soak-token",
            "WHATSAPP_PHONE_NUMBER_ID": "1234567890",
            "WHATSAPP_APP_SECRET": "soak-app-secret",
            "WHATSAPP_VERIFY_TOKEN": "soak-verify-token",
            "ADMIN_API_KEY": "",
            "DATA_HASH_KEY": "soak-data-hash-key-" * 2,
            "LOG_DIR": "",
            "LOG_LEVEL": "INFO",
            "CHAT_QUIET_SECONDS": "0",
            "REMINDER_CHECK_TEMPLATE": CHECK_TEMPLATE,
        }
        with self.log.open("ab") as log:
            self.process = subprocess.Popen(
                [sys.executable, "-m", "app.worker_main"],
                cwd=ROOT,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
            )

    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def kill(self) -> None:
        if self.process is not None:
            self.process.kill()
            self.process.wait(30)
            self.process = None


def keep_awake() -> None:
    """Ask Windows not to sleep while this process runs; nothing is changed for good."""
    if sys.platform == "win32":
        es_continuous, es_system_required = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(es_continuous | es_system_required)


# --- The soak --------------------------------------------------------------------------


@dataclass
class Soak:
    pool: asyncpg.Pool
    meta: LoggedMeta
    worker: Worker
    out: Path
    plan: list[Planned]
    phones: list[str]
    created: dict[int, datetime] = field(default_factory=dict)  # by number
    reminder_ids: dict[int, int] = field(default_factory=dict)  # number -> id
    messages: dict[int, list[datetime]] = field(default_factory=dict)  # by user
    presses: dict[int, list[datetime]] = field(default_factory=dict)  # by number
    seen_questions: dict[int, float] = field(default_factory=dict)  # occurrence -> seen at
    answered: set[int] = field(default_factory=set)
    restarts: list[str] = field(default_factory=list)
    passed: bool = True

    def note(self, line: str) -> None:
        stamped = f"{datetime.now():%Y-%m-%d %H:%M:%S} {line}"
        print(stamped, flush=True)
        with (self.out / "progress.log").open("a", encoding="utf-8") as file:
            file.write(stamped + "\n")

    def report(self, lines: list[str]) -> None:
        with (self.out / "report.md").open("a", encoding="utf-8") as file:
            file.write("\n".join(lines) + "\n")

    async def now(self) -> datetime:
        async with self.pool.acquire() as conn:
            return await conn.fetchval("SELECT now()")

    async def set_up(self) -> None:
        now = await self.now()
        async with self.pool.acquire() as conn:
            ids = []
            for n, phone in enumerate(self.phones):
                user = await users.invite(conn, phone=phone)
                await users.activate_if_invited(conn, user.id)
                last = now - CLOSED_AGO if n in CLOSED_USERS else now
                await conn.execute(
                    "UPDATE conversations SET last_user_message_at = $2 WHERE user_id = $1",
                    user.id,
                    last,
                )
                ids.append(user.id)
                self.messages[n] = [last]
            # Housekeeping runs at the start anyway; nothing in it touches this test.
            for item in self.plan:
                reminder = await reminders.add(
                    conn,
                    user_id=ids[item.user],
                    text=item.text,
                    timezone=TIMEZONE,
                    first_local=to_local(item.first, TIMEZONE),
                    repeat=item.repeat,
                    next_at=item.first,
                )
                created = self.messages[item.user][0] if item.user in CLOSED_USERS else now
                # A closed user's reminders were set when they last wrote.
                await conn.execute(
                    "UPDATE reminders SET created_at = $2 WHERE id = $1", reminder.id, created
                )
                await schedule_occurrence(conn, reminder, item.first)
                self.created[item.number] = created
                self.reminder_ids[item.number] = reminder.id

    async def answer_questions(self) -> None:
        """User 4 answers Yes to each question a minute after it came."""
        yes_phone = self.phones[YES_USER]
        for message in self.meta.messages:
            found = QUESTION.search(json.dumps(message))
            if not found or message.get("to") != yes_phone:
                continue
            occurrence = int(found.group(1))
            self.seen_questions.setdefault(occurrence, time.monotonic())
            waited = time.monotonic() - self.seen_questions[occurrence]
            if occurrence in self.answered or waited < ANSWER_AFTER.total_seconds():
                continue
            number = number_of(message)
            sent = await self.now()
            saved = await save_message(
                self.pool,
                InboundMessage(
                    wa_message_id=f"wamid.soak.yes.{occurrence}",
                    phone=yes_phone,
                    wa_user_id=None,
                    display_name=None,
                    sent_at=sent,
                    type="button",
                    text="Yes, keep it",
                    reply_to_wa_id=message.get("id"),
                    details={"payload": f"chk:{occurrence}:yes"},
                ),
            )
            self.answered.add(occurrence)
            self.messages[YES_USER].append(sent)
            if number is not None:
                self.presses.setdefault(number, []).append(sent)
            self.note(f"user {YES_USER} answered Yes to occurrence {occurrence} ({saved.outcome})")

    async def quiet(self) -> bool:
        """Every due reminder fired and sent, and nothing due in the next minute."""
        async with self.pool.acquire() as conn:
            busy = await conn.fetchval(
                """
                SELECT (SELECT count(*) FROM outbound_messages
                        WHERE status NOT IN ('sent', 'delivered', 'read'))
                     + (SELECT count(*) FROM events WHERE processed_at IS NULL)
                     + (SELECT count(*) FROM jobs WHERE kind = ANY($1::text[])
                        AND (status = 'running'
                             OR (status = 'pending' AND due_at <= now() + interval '60 s')))
                """,
                list(REMINDER_JOBS),
            )
        return busy == 0

    async def check(self, label: str) -> bool:
        deadline = time.monotonic() + QUIET_TIMEOUT_S
        quiet = False
        while time.monotonic() < deadline:
            before = len(self.meta.messages)
            if await self.quiet():
                await asyncio.sleep(5)
                if len(self.meta.messages) == before and await self.quiet():
                    quiet = True
                    break
            await asyncio.sleep(2)
        cutoff = await self.now() - timedelta(seconds=30)
        async with self.pool.acquire() as conn:
            occurrences = await conn.fetch(
                "SELECT reminder_id, due_at, outcome, fired_at FROM reminder_occurrences"
            )
            states = {
                row["id"]: row
                for row in await conn.fetch(
                    "SELECT id, status, stop_reason, stopped_at FROM reminders"
                )
            }
            stuck = await conn.fetch(
                "SELECT id, status FROM outbound_messages "
                "WHERE status NOT IN ('sent', 'delivered', 'read')"
            )
        sent = [m for m in self.meta.messages if m.get("type") in ("interactive", "template")]
        per_number = Counter(number_of(m) for m in sent)
        refs = Counter(m.get("biz_opaque_callback_data") for m in sent)
        by_reminder: dict[int, list[asyncpg.Record]] = {}
        for row in occurrences:
            by_reminder.setdefault(row["reminder_id"], []).append(row)

        problems: list[str] = []
        if not quiet:
            problems.append("no quiet moment was found in 15 minutes; checked anyway")
        problems += [f"outbound {row['id']} is {row['status']}" for row in stuck]
        problems += [
            f"outbound ref {ref} reached Meta {n} times" for ref, n in refs.items() if n > 1
        ]
        total_expected = 0
        for item in self.plan:
            rid = self.reminder_ids[item.number]
            rows = by_reminder.get(rid, [])
            want = expected(
                item,
                self.created[item.number],
                self.messages[item.user],
                self.presses.get(item.number, []),
                cutoff,
            )
            total_expected += len(want.dues)
            got = {row["due_at"] for row in rows}
            missing = [d for d in want.dues if d not in got and not near(d, want.boundaries)]
            extra = [d for d in got if d not in want.dues and not near(d, want.boundaries)]
            missed = [row["due_at"] for row in rows if row["outcome"] == "missed"]
            delivered = per_number.get(item.number, 0)
            should_send = len(rows) - len(missed)
            name = item.text
            if missing:
                problems.append(f"{name}: lost {[f'{d:%d %H:%M}' for d in missing]}")
            if extra:
                problems.append(f"{name}: unexpected {[f'{d:%d %H:%M}' for d in extra]}")
            if missed:
                problems.append(f"{name}: missed (worker down too long) {len(missed)}")
            if delivered != should_send:
                problems.append(f"{name}: {should_send} to send, Meta got {delivered}")
            state = states[rid]
            if want.stops_at is not None and want.stops_at + timedelta(minutes=10) < cutoff:
                stopped = state["stopped_at"]
                if state["status"] != "stopped" or state["stop_reason"] != "no_answer":
                    problems.append(f"{name}: should have stopped, is {state['status']}")
                elif stopped is not None and abs(stopped - want.stops_at) > timedelta(minutes=10):
                    problems.append(f"{name}: stopped at {stopped:%d %H:%M}, not near the deadline")
        asked = sum(1 for row in occurrences if row["outcome"] == "asked")
        stopped = sum(1 for s in states.values() if s["status"] == "stopped")
        ok = not problems
        self.passed = self.passed and ok
        lines = [
            "",
            f"## {label}: {'passed' if ok else 'NOT passed'}",
            "",
            f"- Checked up to: {cutoff.astimezone():%Y-%m-%d %H:%M:%S}",
            f"- Occurrences up to then: expected {total_expected}, in the database "
            f"{sum(1 for row in occurrences if row['due_at'] <= cutoff)}",
            f"- Messages at the stand-in Meta (reminders and questions): {len(sent)}",
            f"- Questions asked: {asked}; answered Yes: {len(self.answered)}; stopped: {stopped}",
            f"- Worker restarts: {', '.join(self.restarts) or 'none'}",
        ]
        lines += ["", "Problems:", *[f"- {p}" for p in problems]] if problems else []
        self.report(lines)
        self.note(f"{label}: {'passed' if ok else 'NOT passed'} ({len(problems)} problem(s))")
        return ok


async def make_schema(dsn: str, schema: str) -> None:
    admin = await asyncpg.connect(require_test_database(dsn), timeout=10)
    try:
        await init_connection(admin)
        await admin.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
        await admin.execute(f'CREATE SCHEMA "{schema}"')
        await admin.execute(f'SET search_path TO "{schema}", public')
        await run_migrations(admin, load_migrations())
    finally:
        await admin.close()


async def drop_schema(dsn: str, schema: str) -> None:
    admin = await asyncpg.connect(require_test_database(dsn), timeout=10)
    try:
        await admin.execute(f'DROP SCHEMA "{schema}" CASCADE')
    finally:
        await admin.close()


def with_search_path(dsn: str, schema: str) -> str:
    joiner = "&" if "?" in dsn else "?"
    return f"{dsn}{joiner}search_path={schema},public"


async def run(args: argparse.Namespace) -> bool:
    dsn = get_settings().TEST_DATABASE_URL
    started = datetime.now()
    schema = f"{SCHEMA_PREFIX}{started:%Y%m%d_%H%M}"
    out: Path = args.out or ROOT / "soak_results" / schema
    out.mkdir(parents=True, exist_ok=True)
    await make_schema(dsn, schema)
    pool = await create_pool(
        dsn,
        app_name="wa_agent_soak",
        max_size=2,
        server_settings=WORKER_SERVER_SETTINGS,
        search_path=f"{schema},public",
    )
    hours = timedelta(hours=args.hours)
    check_at = timedelta(hours=min(args.check_at, args.hours))
    kill_at = timedelta(hours=args.kill_at)
    try:
        with LoggedMeta(out / "meta.jsonl") as meta:
            start = await pool.fetchval("SELECT now()")
            worker = Worker(with_search_path(dsn, schema), meta.base_url, out / "worker.log")
            soak = Soak(
                pool,
                meta,
                worker,
                out,
                plan(start, check_at),
                [f"91999000{n:04d}" for n in range(USERS)],
            )
            await soak.set_up()
            soak.report(
                [
                    f"# Reminder soak {schema}",
                    "",
                    f"- Started: {started:%Y-%m-%d %H:%M}; runs {args.hours:g} hours; "
                    f"checks at {check_at.total_seconds() / 3600:g} hours and at the end",
                    f"- Code: {commit()}",
                    f"- {len(soak.plan)} reminders for {USERS} users; users "
                    f"{', '.join(map(str, CLOSED_USERS))} wrote 25 hours before the start; "
                    f"user {YES_USER} answers Yes",
                    f"- One forced kill at {args.kill_at:g} hours, down {args.down_minutes:g} min",
                ]
            )
            soak.note(f"started: schema {schema}, {len(soak.plan)} reminders, out {out}")
            worker.start()
            begin = time.monotonic()
            killed = checked = False
            next_progress = timedelta(0)
            while True:
                elapsed = timedelta(seconds=time.monotonic() - begin)
                if not killed and elapsed >= kill_at:
                    worker.kill()
                    soak.note(f"worker killed; down for {args.down_minutes:g} min")
                    await asyncio.sleep(args.down_minutes * 60)
                    worker.start()
                    soak.restarts.append(f"forced at {datetime.now():%d %b %H:%M}")
                    killed = True
                if not worker.running():
                    soak.note("the worker stopped by itself; starting it again")
                    soak.restarts.append(f"UNPLANNED at {datetime.now():%d %b %H:%M}")
                    soak.passed = False
                    worker.start()
                await soak.answer_questions()
                if elapsed >= next_progress:
                    soak.note(f"{elapsed}: {len(meta.messages)} messages at the stand-in Meta")
                    next_progress += PROGRESS_EVERY
                if not checked and elapsed >= check_at and check_at < hours:
                    await soak.check(f"Check at {check_at.total_seconds() / 3600:g} hours")
                    checked = True
                if elapsed >= hours:
                    await soak.check(f"Final check at {args.hours:g} hours")
                    break
                await asyncio.sleep(TICK_S)
            worker.kill()
    finally:
        await pool.close()
    if soak.passed:
        await drop_schema(dsn, schema)
        soak.note("every check passed; the schema is dropped")
    else:
        soak.note(f"a check failed; the schema {schema} is kept for a look")
    return soak.passed


def commit() -> str:
    found = subprocess.run(
        ["git", "log", "-1", "--format=%h %s"], cwd=ROOT, capture_output=True, text=True
    )
    return found.stdout.strip() or "unknown"


def main() -> None:
    parser = argparse.ArgumentParser(description="Soak test of the reminders.")
    parser.add_argument("--hours", type=float, default=72.0, help="how long it runs")
    parser.add_argument("--check-at", type=float, default=24.0, help="hours to the first check")
    parser.add_argument("--kill-at", type=float, default=6.0, help="hours to the forced kill")
    parser.add_argument("--down-minutes", type=float, default=3.0, help="minutes it stays down")
    parser.add_argument("--out", type=Path, help="folder for the report and logs")
    args = parser.parse_args()
    use_utf8_console()
    keep_awake()
    sys.exit(0 if asyncio.run(run(args)) else 1)


if __name__ == "__main__":
    main()
