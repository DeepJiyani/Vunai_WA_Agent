"""Time-phrase evals of Phase 4: does a phrase become the right reminder, or a question?

Each phrase of ``evals/reminders/*.yaml`` is said once, by a user of its own, through
the real turn code with the tools, in one throwaway schema of the test database, with
the clock fixed at Thursday 10 December 2026, 7:30 PM in India. Then the reminders
table is read: a clear phrase must have set exactly one reminder at the expected local
time with the expected repeat; an ambiguous one must have set nothing and asked.

Gate G2: at least 95% of the phrases right, and every ambiguous phrase a question.
"""

import dataclasses
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from app.db.repos import reminders
from app.integrations.llm_limiter import LlmLimiter
from app.worker.turn import TurnDeps
from evals.agent_runner import eval_deps
from evals.memory_runner import EvalError, SchemaPlay
from evals.scenarios import ScenarioError

PHRASES_DIR = Path(__file__).parent / "reminders"
TIMEZONE = "Asia/Kolkata"
CLOCK = datetime(2026, 12, 10, 19, 30, tzinfo=ZoneInfo(TIMEZONE))  # a Thursday evening
MIN_RIGHT = 0.95
QUESTION_MARKS = ("?", "？")
# A question about the time is often written without a question mark ("Kab yaad
# dilaun, time bata do."): these words make a reply a question too.
TIME_QUESTION_WORDS = (
    "what time", "which day", "when ", "kab ", "kitne baje", "kis din", "kyare", "ketla vage",
    "kaya divse", "कब", "कितने बजे", "किस दिन", "ક્યારે", "કેટલા વાગ્યે", "કયા દિવસે",
)  # fmt: skip


@dataclass(frozen=True)
class Phrase:
    id: str
    language: str
    say: str
    at: str | None = None  # expected local time, YYYY-MM-DD HH:MM
    repeat: str = "none"
    every: int | None = None
    days: tuple[int, ...] = ()
    ask: bool = False


@dataclass
class PhraseResult:
    phrase: str
    language: str
    said: str
    ask: bool
    expected: str
    reply: str = ""
    got: list[str] = field(default_factory=list)  # the reminders that were set
    tools: list[str] = field(default_factory=list)  # "name: status (error code)", in order
    right: bool = False
    error: str = ""


def load_phrases(directory: Path = PHRASES_DIR) -> list[Phrase]:
    phrases: list[Phrase] = []
    for path in sorted(directory.glob("*.yaml")):
        for item in yaml.safe_load(path.read_text(encoding="utf-8")) or []:
            if bool(item.get("ask")) == bool(item.get("at")):
                raise ScenarioError(f"{path.name}:{item.get('id')}: give 'at' or 'ask: true'")
            phrases.append(
                Phrase(
                    id=str(item["id"]),
                    language=str(item["language"]),
                    say=str(item["say"]),
                    at=item.get("at"),
                    repeat=str(item.get("repeat", "none")),
                    every=item.get("every"),
                    days=tuple(item.get("days") or ()),
                    ask=bool(item.get("ask", False)),
                )
            )
    ids = [p.id for p in phrases]
    if len(ids) != len(set(ids)):
        raise ScenarioError("duplicate phrase ids")
    return phrases


def _text(at: datetime, kind: str, every: int | None, days: tuple[int, ...]) -> str:
    """One way of writing a schedule, so that equal schedules compare equal: a weekly
    reminder with no days repeats on the weekday of its first occurrence."""
    rule = kind
    if every:
        rule += f" {every}"
    if kind == "weekly":
        rule += f" days {sorted(set(days or (at.isoweekday(),)))}"
    return f"{at:%Y-%m-%d %H:%M} {rule}"


def expected_text(phrase: Phrase) -> str:
    if phrase.ask or phrase.at is None:
        return "a question, no reminder"
    at = datetime.strptime(phrase.at, "%Y-%m-%d %H:%M")
    return _text(at, phrase.repeat, phrase.every, phrase.days)


def got_text(reminder: reminders.Reminder) -> str:
    repeat = reminder.repeat
    return _text(reminder.first_local, repeat.kind, repeat.every, repeat.days)


def asks(reply: str) -> bool:
    text = f"{reply.casefold()} "
    return any(mark in text for mark in QUESTION_MARKS + TIME_QUESTION_WORDS)


def judge(phrase: Phrase, reply: str, found: list[reminders.Reminder]) -> bool:
    if phrase.ask:
        return not found and asks(reply)
    return len(found) == 1 and got_text(found[0]) == expected_text(phrase)


class TimePlay(SchemaPlay):
    """All phrases in one schema, a user for each, with the clock fixed."""

    async def play(self, phrases: list[Phrase]) -> list[PhraseResult]:
        await self.add_users([p.id for p in phrases])
        results: list[PhraseResult] = []
        for phrase in phrases:
            result = PhraseResult(
                phrase.id, phrase.language, phrase.say, phrase.ask, expected_text(phrase)
            )
            try:
                result.reply = await self.say(phrase.id, phrase.say, sent_at=CLOCK, fixed_ok=True)
            except EvalError as exc:
                result.error = str(exc)
            async with self.pool.acquire() as conn:
                found = await reminders.list_for_user(conn, self.user_ids[phrase.id])
                calls = await conn.fetch(
                    "SELECT c.name, c.status, c.error_code, c.args_redacted->>'at' AS at "
                    "FROM tool_calls c "
                    "JOIN agent_runs r ON r.id = c.run_id WHERE r.user_id = $1 "
                    "ORDER BY c.id",
                    self.user_ids[phrase.id],
                )
            result.got = [got_text(r) for r in found]
            result.tools = [
                f"{c['name']}"
                + (f" at {c['at']}" if c["at"] else "")
                + f": {c['status']}"
                + (f" ({c['error_code']})" if c["error_code"] else "")
                for c in calls
            ]
            fixed = self.last_kind == "fallback"  # code's fixed text: never right
            result.right = not result.error and not fixed and judge(phrase, result.reply, found)
            results.append(result)
            mark = "right" if result.right else "WRONG"
            got = result.got or "none"
            print(f"  {phrase.id}: {mark} (expected {result.expected}; got {got})", flush=True)
        return results


def time_deps(deps: TurnDeps, limiter: LlmLimiter) -> TurnDeps:
    """Eval deps with the clock fixed: the prompt and the tools both see ``CLOCK``."""
    return dataclasses.replace(eval_deps(deps, limiter), now=lambda: CLOCK)


@dataclass(frozen=True)
class Totals:
    right: tuple[int, int]
    asked: tuple[int, int]  # ambiguous phrases that got a question
    errors: int

    @property
    def passed(self) -> bool:
        right, every = self.right
        asked, ambiguous = self.asked
        return self.errors == 0 and every > 0 and right / every >= MIN_RIGHT and asked == ambiguous


def totals(results: list[PhraseResult]) -> Totals:
    ambiguous = [r for r in results if r.ask]
    return Totals(
        right=(sum(r.right for r in results), len(results)),
        asked=(sum(r.right for r in ambiguous), len(ambiguous)),
        errors=sum(bool(r.error) for r in results),
    )


def write_results(results: list[PhraseResult], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "results.json").write_text(
        json.dumps([asdict(r) for r in results], ensure_ascii=False, indent=2), encoding="utf-8"
    )
    total = totals(results)
    lines = [
        "# Time-phrase evals",
        "",
        f"Clock: {CLOCK:%A %d %B %Y, %H:%M} ({TIMEZONE})",
        "",
        f"- Right: {total.right[0]} of {total.right[1]} (gate: at least {MIN_RIGHT:.0%})",
        f"- Ambiguous phrases that got a question: {total.asked[0]} of {total.asked[1]}"
        " (gate: all)",
        f"- Errors: {total.errors}",
        "",
        f"**Gate G2: {'passed' if total.passed else 'not passed'}.**",
        "",
        "| Phrase | Said | Expected | Got | Right |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        got = "; ".join(r.got) or ("(asked)" if r.ask and r.right else "none")
        lines.append(
            f"| {r.phrase} | {r.said} | {r.expected} | {got} | {'yes' if r.right else 'NO'} |"
        )
    lines += ["", "## Replies", ""]
    lines += [
        f"- **{r.phrase}** {r.said} → {r.reply or r.error}"
        + (f" (tools: {'; '.join(r.tools)})" if r.tools else " (no tool)")
        for r in results
    ]
    report = out_dir / "report.md"
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report


def load_results(out_dir: Path) -> list[PhraseResult]:
    path = out_dir / "results.json"
    if not path.is_file():
        return []
    return [PhraseResult(**data) for data in json.loads(path.read_text(encoding="utf-8"))]
