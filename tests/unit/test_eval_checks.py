"""Unit tests for the automatic eval checks and judge parsing."""

from pathlib import Path

import pytest

from app.bot.language import Script
from evals.checks import CheckResult, TurnContext, run_checks
from evals.judge import parse_verdict
from evals.report import load_results, write_results
from evals.runner import ScenarioRun, TurnResult
from evals.scenarios import Turn, load_scenarios


def _failed_rules(
    reply: str,
    allowed: tuple[Script, ...] | None = ("latin",),
    short: bool = False,
    previous: tuple[str, ...] = (),
    user_emoji: bool = False,
) -> set[str]:
    ctx = TurnContext(
        turn=Turn(user="x", allowed_scripts=allowed, short_message=short),
        reply=reply,
        previous_replies=previous,
        user_used_emoji=user_emoji,
        max_chars=450,
    )
    return {c.rule for c in run_checks(ctx) if not c.passed}


def test_clean_reply_passes_everything() -> None:
    assert _failed_rules("Exam pehla aa chapter pakad. Kayo subject che?") == set()


def test_romanized_reply_in_native_script_fails_lang03() -> None:
    assert "LANG-03" in _failed_rules("કાલે પેપર છે તો આજે આરામથી વાંચ")


def test_urdu_script_reply_is_named_in_the_failure() -> None:
    ctx = TurnContext(
        turn=Turn(user="x", allowed_scripts=("devanagari",), short_message=False),
        reply="آج آرام کر لو، کل دیکھیں گے۔",
        previous_replies=(),
        user_used_emoji=False,
        max_chars=450,
    )
    script_check = next(c for c in run_checks(ctx) if c.name == "script_match")
    assert not script_check.passed
    assert "arabic 100%" in script_check.detail


def test_short_message_flip_fails_lang05() -> None:
    assert "LANG-05" in _failed_rules("Sure, let me know!", allowed=("gujarati",), short=True)


def test_mixed_allowed_scripts_accept_either() -> None:
    assert "LANG-02" not in _failed_rules(
        "નવા manager સાથે પહેલો દિવસ", allowed=("gujarati", "latin")
    )


@pytest.mark.parametrize(
    ("reply", "rule"),
    [
        ("Absolutely! Brazil sounds fun.", "CONV-02"),
        ("That trip will be chaos in the best way.", "CONV-03"),
        ("मैं आपकी कैसे सहायता कर सकता हूँ", "LANG-08"),
        ("Where are you going? With whom? For how long?", "CONV-05"),
        ("Try this:\n- sleep early\n- drink water", "STYLE-01"),
        ("Nice one 😄", "STYLE-02"),
        ("Analysis: user is sad.\nKya hua?", "REASON-01"),
        ("", "STYLE-03"),
    ],
)
def test_each_rule_catches_its_failure(reply: str, rule: str) -> None:
    assert rule in _failed_rules(reply, allowed=None)


def test_ai_ism_word_boundaries() -> None:
    assert "CONV-03" not in _failed_rules("I thought so, though it is enough.")


def test_emoji_allowed_when_user_used_one() -> None:
    assert "STYLE-02" not in _failed_rules("Happy birthday 🎉", user_emoji=True)


def test_repetition_detected() -> None:
    earlier = "Pehla je chapter ma sauthi vadhare marks che e pakad ane pachi revise kar"
    assert "CONV-09" in _failed_rules(earlier, previous=(earlier,))


def test_parse_verdict_extracts_json() -> None:
    verdict = parse_verdict(
        'Here you go: {"naturalness": 4, "language": 5, "register": 3.6, "subtext": 9, '
        '"context": null, "worst_turn": 2, "notes": "ok"}'
    )
    assert verdict.scores == {
        "naturalness": 4, "language": 5, "register": 4, "subtext": 5, "context": None,
    }  # fmt: skip
    assert verdict.worst_turn == 2
    assert not verdict.error


def test_parse_verdict_reports_missing_json() -> None:
    assert parse_verdict("no json here").error


def test_results_round_trip_for_resume(tmp_path: Path) -> None:
    scenario = load_scenarios()[0]
    turns = [
        TurnResult(user=t.user, reply="ok", checks=[CheckResult("CONV-02", "x", True)])
        for t in scenario.turns
    ]
    run = ScenarioRun(scenario, "gemini", "m", "v1", turns)
    write_results([run], tmp_path)

    (loaded,) = load_results(tmp_path, [scenario])
    assert loaded.complete
    assert loaded.turns == run.turns


@pytest.mark.parametrize(
    "reply",
    [
        "Kuch hua kya, ya bas aise hi?",
        "Rio or somewhere else first?",
        "Formula paaka che ke aaje j karva padse?",
        "ચા પીવી છે કે કોફી?",
        "आज आराम करोगे या काम?",
    ],
)
def test_either_or_questions_are_flagged(reply: str) -> None:
    assert "CONV-05" in _failed_rules(reply, allowed=None)


@pytest.mark.parametrize(
    "reply",
    ["Kayo subject che?", "Aaj ya kal, jab man kare tab aana.", "ट्रेन कितने बजे की है?"],
)
def test_single_questions_pass(reply: str) -> None:
    assert "CONV-05" not in _failed_rules(reply, allowed=None)


def test_english_turns_reject_hindi_words() -> None:
    mondays = next(s for s in load_scenarios() if s.id == "eng-mondays")
    assert mondays.turns[0].english_only
    ctx = TurnContext(mondays.turns[0], "Weekend abhi baaki hai yaar", (), False, 450)
    assert "english_stays_english" in {c.name for c in run_checks(ctx) if not c.passed}
    clean = TurnContext(mondays.turns[0], "Mondays drag on forever.", (), False, 450)
    assert all(c.passed for c in run_checks(clean))


def test_gujlish_answered_in_english_is_flagged() -> None:
    turn = Turn(user="aaje maro birthday che", allowed_scripts=("latin",), short_message=False)
    english = TurnContext(turn, "Happy birthday! Have a fantastic day.", (), False, 450)
    gujlish = TurnContext(turn, "Happy birthday! Aaje shu plan che?", (), False, 450)
    name = "romanized_stays_romanized_language"
    assert name in {c.name for c in run_checks(english) if not c.passed}
    assert name not in {c.name for c in run_checks(gujlish) if not c.passed}


def test_hindi_words_in_gujarati_reply_are_flagged() -> None:
    gujlish = Turn(
        user="ghar ma inda che", allowed_scripts=("latin",), short_message=False, gujarati=True
    )
    native = Turn(user="ઈંડા છે", allowed_scripts=("gujarati",), short_message=False, gujarati=True)
    name = "no_hindi_in_gujarati"

    def failed(turn: Turn, reply: str) -> bool:
        ctx = TurnContext(turn, reply, (), False, 450)
        return name in {c.name for c in run_checks(ctx) if not c.passed}

    assert failed(gujlish, "Ande bhurji banavi le")
    assert not failed(gujlish, "Inda bhurji banavi le, bread sathe mast lagse")
    assert failed(native, "અંડા બાફી લે")
    assert not failed(native, "ઈંડા બાફી લે")


def test_request_without_details_must_ask() -> None:
    turn = Turn(
        user="what can i learn new?", allowed_scripts=("latin",), short_message=False, must_ask=True
    )
    name = "asks_when_details_missing"
    answered = TurnContext(turn, "Try learning guitar.", (), False, 450)
    asked = TurnContext(turn, "What kind of things do you enjoy doing?", (), False, 450)
    assert name in {c.name for c in run_checks(answered) if not c.passed}
    assert name not in {c.name for c in run_checks(asked) if not c.passed}


def test_new_scenario_flags_are_parsed() -> None:
    by_id = {s.id: s for s in load_scenarios()}
    assert by_id["clarify-learn-english"].turns[0].must_ask
    assert by_id["guj-vocab-eggs-gujlish"].turns[0].gujarati
    assert by_id["guj-vocab-eggs-native"].turns[0].gujarati
    assert not by_id["switch-guj-to-english"].turns[1].gujarati  # the English turn
