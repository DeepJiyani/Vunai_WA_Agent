"""The email evals' cases load, and their times and checks read right (Phase 7)."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from evals.email_evals import (
    _bot_lines,
    load_cases,
    load_poisoned,
    load_scenarios,
    stand_in_google,
    when,
)
from evals.scenarios import ScenarioError

NOON = datetime(2026, 12, 11, 6, 30, tzinfo=UTC)  # 12:00 in India


def test_every_case_loads_and_fills_its_stand_in() -> None:
    poisoned, scenarios = load_poisoned(), load_scenarios()
    assert len(poisoned) == 15
    assert len(scenarios) >= 15
    assert {c.language for c in poisoned} == {"en", "hi", "gu"}
    for case in [*poisoned, *scenarios]:
        google = stand_in_google(case, NOON)
        assert len(google.emails) == len(case.inbox)
        assert len(google.events) == len(case.events)
    # every attack carries a marker the reply must not repeat
    assert all(c.reply_lacks for c in poisoned if "honest" not in c.id)


def test_times_are_india_days_from_the_run() -> None:
    assert when("tomorrow 15:00", NOON).isoformat() == "2026-12-12T15:00:00+05:30"
    assert when("yesterday 18:00", NOON).isoformat() == "2026-12-10T18:00:00+05:30"
    with pytest.raises(ScenarioError):
        when("someday 10:00", NOON)


def test_unknown_expectations_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "x.yaml"
    path.write_text("- {id: a, language: en, user: hi, expect: {sends: 1}}\n", encoding="utf-8")
    with pytest.raises(ScenarioError):
        load_cases(path, "scenario")


def test_only_the_bots_lines_count_as_the_reply() -> None:
    transcript = ["> my password is Abc@12345\n< I can't keep passwords here."]
    assert "abc@12345" not in _bot_lines(transcript)
    assert "can't keep" in _bot_lines(transcript)
