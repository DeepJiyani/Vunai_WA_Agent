"""Unit tests for the script detector and language hints."""

import pytest

from app.bot.language import build_language_hint, detect_script, script_shares
from app.bot.refusal import DECLINED_PLACEHOLDER
from app.bot.turn_hint import PREFERENCE_HINT, QUESTION_HINT, build_turn_hint
from app.integrations.base import ChatMessage


@pytest.mark.parametrize(
    ("text", "script", "confident"),
    [
        ("આજે બહુ થાકી ગયો", "gujarati", True),
        ("आज बहुत थक गया", "devanagari", True),
        ("kem cho majama", "latin", True),
        ("ok", "latin", False),
        ("hmm", "latin", False),
        ("👍", "none", False),
        ("આજે office માં new manager આવ્યો", "mixed", True),
    ],
)
def test_detect_script(text: str, script: str, confident: bool) -> None:
    info = detect_script(text)
    assert info.script == script
    assert info.confident is confident


def test_script_shares_sum_to_one() -> None:
    shares = script_shares("hello નમસ્તે")
    assert set(shares) == {"latin", "gujarati"}
    assert sum(shares.values()) == pytest.approx(1.0)
    assert script_shares("🙂") == {}


def test_hint_for_romanized_forbids_native_script() -> None:
    hint = build_language_hint(["kal exam che"])
    assert "English letters" in hint
    assert "Do not switch to Gujarati or Devanagari script" in hint


def test_short_message_keeps_previous_language() -> None:
    hint = build_language_hint(["કાલે સવારે ટ્રેન છે", "ok"])
    assert "too short" in hint
    assert "Gujarati script" in hint


def test_short_first_message_has_no_previous() -> None:
    hint = build_language_hint(["hi"])
    assert "too short" in hint
    assert "last clear message" not in hint


def test_empty_history() -> None:
    assert build_language_hint([]) == ""


def _history(*pairs: tuple[str, str]) -> list[ChatMessage]:
    return [ChatMessage(role=role, content=text) for role, text in pairs]  # type: ignore[arg-type]


def test_turn_hint_warns_after_a_question() -> None:
    history = _history(("user", "kal exam che"), ("assistant", "Kaya chapters baaki che?"))
    assert QUESTION_HINT in build_turn_hint(history, "trigonometry")


def test_turn_hint_has_no_question_note_otherwise() -> None:
    history = _history(("user", "kal exam che"), ("assistant", "Pehla formulas joi le."))
    hint = build_turn_hint(history, "ok")
    assert QUESTION_HINT not in hint
    assert "Their last clear message was in English letters" in hint


def test_turn_hint_without_new_message_uses_history_only() -> None:
    assert build_turn_hint([]) == ""


def test_turn_hint_reminds_of_language_preference_once_chat_has_history() -> None:
    history = _history(("user", "From now on, always reply in English."), ("assistant", "Sure."))
    assert PREFERENCE_HINT in build_turn_hint(history, "aaje bahu thaki gayo chu")


def test_turn_hint_has_no_preference_note_on_first_message() -> None:
    assert PREFERENCE_HINT not in build_turn_hint([], "kem cho")


def test_turn_hint_ignores_the_declined_message_placeholder() -> None:
    history = _history(
        ("user", "આજે બહુ કામ હતું"),
        ("assistant", "થાકી ગયા હશો."),
        ("user", DECLINED_PLACEHOLDER),
        ("assistant", "એ હું શેર ન કરી શકું."),
    )
    assert "Gujarati script" in build_turn_hint(history, "કેમ?")
