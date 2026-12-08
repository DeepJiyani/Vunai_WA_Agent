"""The local token estimate against Gemini's own counts (U5)."""

import json
from pathlib import Path

import pytest

from app.bot.language import detect_script
from app.bot.tokens import estimate_tokens

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "token_counts.json"
# Each entry: a text and what Gemini counted for it (scripts/calibrate_tokens.py --count).
COUNTED: list[dict] = json.loads(FIXTURE.read_text(encoding="utf-8"))["texts"]

# How far above the real count the estimate may be. Plain English is the worst case.
MOST_FOR_ONE_TEXT = 2.3
MOST_IN_TOTAL = 1.4


def test_the_fixture_covers_every_kind_of_text() -> None:
    scripts = {detect_script(entry["text"]).script for entry in COUNTED}
    assert {"gujarati", "devanagari", "latin", "mixed", "none"} <= scripts
    assert {entry["source"] for entry in COUNTED} == {"turn", "burst", "fixed", "reply"}
    assert len(COUNTED) >= 60


def test_the_estimate_is_never_below_geminis_count() -> None:
    too_low = [e["text"] for e in COUNTED if estimate_tokens(e["text"]) < e["tokens"]]
    assert too_low == []


def test_the_estimate_is_not_far_above_geminis_count() -> None:
    far_above = [
        e["text"] for e in COUNTED if estimate_tokens(e["text"]) > MOST_FOR_ONE_TEXT * e["tokens"]
    ]
    assert far_above == []

    real = sum(e["tokens"] for e in COUNTED)
    estimate = sum(estimate_tokens(e["text"]) for e in COUNTED)
    assert estimate <= MOST_IN_TOTAL * real


def test_no_text_is_no_tokens() -> None:
    assert estimate_tokens("") == 0


@pytest.mark.parametrize(
    ("text", "tokens"),
    [
        ("ok", 3),  # 1 for the text, 0.5 + 2 x 0.3 for the word: 2.1, rounded up
        ("ok   \n\n ok", 4),  # spaces and line breaks are free
        ("છે", 3),
        ("है", 2),
        ("👍", 4),
        ("2000", 7),
        ("?", 2),
    ],
)
def test_what_single_pieces_cost(text: str, tokens: int) -> None:
    assert estimate_tokens(text) == tokens


def test_a_script_that_was_not_measured_costs_a_token_a_letter() -> None:
    urdu = "آپ کیسے ہیں"
    letters = sum(1 for char in urdu if char.isalpha())
    assert estimate_tokens(urdu) == letters + 1


def test_more_text_never_costs_less() -> None:
    text = "કાલે સવારે 9 વાગ્યે exam છે, yaad karavje 🙏"
    costs = [estimate_tokens(text[:length]) for length in range(len(text) + 1)]
    assert costs == sorted(costs)
