"""The check of what the user said about the time, over every time-eval phrase.

With the whole phrase as ``heard``: a clear phrase passes at its expected date; an
ambiguous one is refused (a passed "today" time with the date the model chose on 10
December 2026, tomorrow).
"""

from datetime import date, datetime

import pytest

from app.reminders.heard import unclear
from evals.time_evals import CLOCK, load_phrases

PHRASES = load_phrases()
TODAY = CLOCK.date()
TOMORROW = date(2026, 12, 11)


@pytest.mark.parametrize("phrase", PHRASES, ids=[p.id for p in PHRASES])
def test_every_eval_phrase(phrase) -> None:  # type: ignore[no-untyped-def]
    if phrase.ask:
        assert unclear(phrase.say, phrase.say, local_date=TOMORROW, today=TODAY) is not None
    else:
        assert phrase.at is not None
        local = datetime.strptime(phrase.at, "%Y-%m-%d %H:%M").date()
        assert unclear(phrase.say, phrase.say, local_date=local, today=TODAY) is None


@pytest.mark.parametrize(
    ("heard", "code"),
    [
        ("kal 8 vage", "am_or_pm"),
        ("kal savare 8 vage", None),
        ("at 21:30", None),
        ("in an hour", None),
        ("saanje", "hour_missing"),
        ("aaje 3 pm", "passed_today"),
        ("tomorrow at 9 am", "time_not_heard"),  # not what the user wrote
    ],
)
def test_the_rules(heard: str, code: str | None) -> None:
    said = f"please remind me {heard} kal savare 8 vage at 21:30 in an hour saanje aaje 3 pm"
    if heard == "tomorrow at 9 am":
        said = "remind me kal at 9"
    problem = unclear(heard, said, local_date=TOMORROW, today=TODAY)
    assert (problem.code if problem else None) == code


def test_without_the_users_text_only_the_words_are_checked() -> None:
    assert unclear("at 5", "", local_date=TOMORROW, today=TODAY) is not None
    assert unclear("at 5 pm", "", local_date=TOMORROW, today=TODAY) is None
