"""What a run did, written by code: the digest for the next turns, and the report for
the user when the run cannot end with the model's own reply."""

from collections.abc import Iterable

from app.agent.registry import Report, ReportAction
from app.db.repos.agent_runs import MAX_DIGEST_CHARS
from app.db.repos.users import Language
from app.messaging.fallbacks import FallbackKey, fallback_text

_REPORT_KEYS: dict[ReportAction, FallbackKey] = {
    "saved": "report_saved",
    "forgot": "report_forgot",
    "language": "report_language",
    "reminder_set": "report_reminder_set",
    "reminder_cancelled": "report_reminder_cancelled",
}


def build_digest(lines: Iterable[str]) -> str | None:
    """The digest of a run from its tools' digest lines, or None when no tool left one.

    Lines that do not fit in the digest's size are left out whole, never cut.
    """
    kept: list[str] = []
    size = 0
    for line in (line.strip() for line in lines):
        if not line:
            continue
        cost = len(line) + (1 if kept else 0)
        if size + cost > MAX_DIGEST_CHARS:
            break
        kept.append(line)
        size += cost
    return "\n".join(kept) or None


def report_lines(reports: Iterable[Report], language: Language) -> list[str]:
    """One line per change, in the user's language."""
    return [fallback_text(_REPORT_KEYS[r.action], language, detail=r.detail) for r in reports]


def with_report(text: str, reports: Iterable[Report], language: Language) -> str:
    """A fixed text followed by what the run did, if it did anything the user must know."""
    lines = report_lines(reports, language)
    if not lines:
        return text
    heading = fallback_text("report_heading", language)
    return "\n\n".join([text, "\n".join([heading, *lines])])
