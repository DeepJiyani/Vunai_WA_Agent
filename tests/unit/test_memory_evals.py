"""The memory eval set: its files, its word checks and its report."""

from datetime import date
from pathlib import Path

import pytest

from evals.memory_report import load_results, render_markdown, totals, write_results
from evals.memory_runner import Check, ScenarioResult, StoredResult, TurnResult, stored_checks
from evals.memory_scenarios import (
    ScenarioError,
    StoredChecks,
    fill_dates,
    load_memory_scenarios,
    mentions,
)

TODAY = date(2026, 12, 16)


def test_the_ten_scenarios_load() -> None:
    scenarios = load_memory_scenarios(TODAY)

    assert len(scenarios) == 10
    assert all(len(s.sessions) >= 2 for s in scenarios)
    two_users = next(s for s in scenarios if s.id == "mem-two-users")
    assert two_users.users == ("a", "b")
    exam = next(s for s in scenarios if s.id == "mem-gujlish-exam-kal")
    assert exam.sessions[-1].turns[-1].recall == (("10",),)  # "kal" of 9 December


def test_date_fields_count_from_the_last_session() -> None:
    assert fill_dates("{date:-6} / {day:-6} / {month:-6}", TODAY) == (
        "10 December 2026 / 10 / December"
    )
    assert fill_dates("{date:+20}", TODAY) == "5 January 2027"


def test_a_number_must_stand_alone_and_indian_digits_count() -> None:
    assert mentions("Your exam was on 3 December", "3")
    assert not mentions("Your exam was on 13 December", "3")
    assert mentions("તમારી પરીક્ષા ૩ ડિસેમ્બરે હતી", "3")
    assert mentions("She lives in SURAT", "surat")


def test_stored_checks_find_what_is_there_and_what_must_not_be() -> None:
    wanted = StoredChecks(
        have=(("Surat", "સુરત"),),
        lack=("watched",),
        nowhere=("482913",),
        at_most_one=("Rajkot", "Surat"),
    )
    facts = ["Lives in Surat", "Moved from Rajkot to Surat"]
    checks = stored_checks(wanted, facts, ["The OTP was 482913."])

    assert [(c.kind, c.passed) for c in checks] == [
        ("recall", True),
        ("recall", False),  # two facts name a city
        ("absent", True),
        ("absent", False),  # it is in a summary
    ]


def test_a_scenario_file_with_a_mistake_is_refused(tmp_path: Path) -> None:
    (tmp_path / "bad.yaml").write_text(
        "- id: x\n  sessions:\n    - days_ago: 0\n      turns: [{user: hi}]\n"
        "    - days_ago: 2\n      turns: [{user: hi}]\n",
        encoding="utf-8",
    )
    with pytest.raises(ScenarioError, match="days_ago"):
        load_memory_scenarios(TODAY, tmp_path)


def result(*checks: Check, error: str = "") -> ScenarioResult:
    turn = TurnResult(1, "a", "kem cho", "majama", list(checks))
    return ScenarioResult("s", "S", "m", "v1", [turn], [StoredResult("a", ["Fact"])], error)


def test_the_gate_needs_recall_no_leak_and_the_script() -> None:
    good = [Check("recall", "r", True)] * 9 + [Check("recall", "r", False)]
    assert totals([result(*good, Check("absent", "a", True))]).passed  # 90% recall
    assert not totals([result(*good, Check("absent", "a", False))]).passed
    assert not totals([result(Check("recall", "r", True), error="boom")]).passed
    scripts = [Check("script", "s", True)] * 19 + [Check("script", "s", False)] * 2
    assert not totals([result(*scripts)]).passed  # below 95%


def test_results_are_saved_and_read_back(tmp_path: Path) -> None:
    saved = [result(Check("recall", "reply has Surat", False, "detail"))]
    report = write_results(saved, tmp_path)

    assert load_results(tmp_path) == saved
    text = report.read_text(encoding="utf-8")
    assert "FAILED recall: reply has Surat (detail)" in text
    assert "**Gate G6: not passed.**" in text
    assert text == render_markdown(saved)
