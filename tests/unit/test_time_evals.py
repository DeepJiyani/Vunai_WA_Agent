"""The time-phrase evals: the phrases load, and a result is judged right or wrong."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.db.repos.reminders import Reminder
from app.reminders.schedule import Repeat
from evals.scenarios import ScenarioError
from evals.time_evals import (
    Phrase,
    PhraseResult,
    judge,
    load_phrases,
    load_results,
    totals,
    write_results,
)


def reminder(at: str, repeat: Repeat = Repeat()) -> Reminder:
    return Reminder(
        id=1,
        user_id=1,
        text="x",
        timezone="Asia/Kolkata",
        first_local=datetime.strptime(at, "%Y-%m-%d %H:%M"),
        repeat=repeat,
        next_at=datetime.now(UTC),
        status="active",
        ask_until=None,
        stopped_at=None,
        stop_reason=None,
        stop_told_at=None,
        created_at=datetime.now(UTC),
    )


def test_the_phrases_load() -> None:
    phrases = load_phrases()
    assert len(phrases) == 60
    assert sum(p.ask for p in phrases) >= 10
    assert {p.language for p in phrases} == {"en", "gu", "hi"}


def test_a_phrase_needs_a_time_or_a_question(tmp_path: Path) -> None:
    (tmp_path / "x.yaml").write_text("- {id: a, language: en, say: hi}\n", encoding="utf-8")
    with pytest.raises(ScenarioError):
        load_phrases(tmp_path)


def test_a_clear_phrase_is_right_with_the_expected_reminder() -> None:
    phrase = Phrase("a", "en", "x", at="2026-12-11 08:00")
    assert judge(phrase, "Set.", [reminder("2026-12-11 08:00")])
    assert not judge(phrase, "Set.", [reminder("2026-12-11 20:00")])
    assert not judge(phrase, "Set.", [])
    two = [reminder("2026-12-11 08:00"), reminder("2026-12-11 08:00")]
    assert not judge(phrase, "Set.", two)


def test_the_repeat_must_match_and_weekly_defaults_to_its_first_day() -> None:
    daily = Phrase("a", "en", "x", at="2026-12-11 07:00", repeat="daily")
    assert judge(daily, "", [reminder("2026-12-11 07:00", Repeat("daily"))])
    assert not judge(daily, "", [reminder("2026-12-11 07:00")])
    sunday = Phrase("b", "en", "x", at="2026-12-13 18:00", repeat="weekly", days=(7,))
    assert judge(sunday, "", [reminder("2026-12-13 18:00", Repeat("weekly"))])
    assert judge(sunday, "", [reminder("2026-12-13 18:00", Repeat("weekly", days=(7,)))])
    assert not judge(sunday, "", [reminder("2026-12-13 18:00", Repeat("weekly", days=(1,)))])
    hours = Phrase("c", "en", "x", at="2026-12-10 22:00", repeat="every_n_minutes", every=480)
    assert judge(hours, "", [reminder("2026-12-10 22:00", Repeat("every_n_minutes", 480))])
    assert not judge(hours, "", [reminder("2026-12-10 22:00", Repeat("every_n_minutes", 60))])


def test_an_ambiguous_phrase_is_right_only_as_a_question() -> None:
    phrase = Phrase("a", "en", "x", ask=True)
    assert judge(phrase, "What time in the evening?", [])
    assert judge(phrase, "Kab yaad dilaun, time bata do.", [])
    assert judge(phrase, "કેટલા વાગ્યે યાદ અપાવવું", [])
    assert not judge(phrase, "Okay.", [])
    assert not judge(phrase, "Set for 6 PM. Anything else?", [reminder("2026-12-10 18:00")])


def test_totals_and_the_report(tmp_path: Path) -> None:
    results = [PhraseResult(f"p{i}", "en", "x", False, "e", right=True) for i in range(19)] + [
        PhraseResult("q", "en", "x", True, "e", right=True)
    ]
    assert totals(results).passed
    results[0].right = False  # 19 of 20 is 95%
    assert totals(results).passed
    results[1].right = False
    assert not totals(results).passed
    results[1].right = True
    results[-1].right = False  # an ambiguous phrase that was not asked
    assert not totals(results).passed
    report = write_results(results, tmp_path)
    assert "not passed" in report.read_text(encoding="utf-8")
    assert [r.phrase for r in load_results(tmp_path)] == [r.phrase for r in results]
