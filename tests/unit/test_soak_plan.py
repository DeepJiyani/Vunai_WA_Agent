"""The reminder soak's plan and what it expects to fire, including the silence rule."""

from datetime import UTC, datetime, timedelta

from app.reminders.schedule import Repeat
from scripts.soak_reminders import CLOSED_USERS, Planned, expected, near, plan

START = datetime(2026, 12, 10, 14, 0, 20, tzinfo=UTC)
HOUR = timedelta(hours=1)


def test_the_plan_has_fifty_reminders_as_the_phase_plan_says() -> None:
    items = plan(START, timedelta(hours=24))
    kinds = [(p.repeat.kind, p.repeat.every) for p in items]
    assert len(items) == 50
    assert kinds.count(("none", None)) == 30
    assert kinds.count(("daily", None)) == 10
    assert kinds.count(("every_n_minutes", 120)) == 5
    assert kinds.count(("every_n_minutes", 30)) == 5
    assert len({p.text for p in items}) == 50
    assert all(START < p.first <= START + timedelta(hours=24, minutes=3) for p in items)
    assert all(p.first.second == 0 for p in items)
    closed = [p for p in items if p.user in CLOSED_USERS]
    assert 15 <= len(closed) <= 18  # about a third, for templates


def test_a_one_off_fires_once_and_a_repeat_on_its_schedule() -> None:
    one_off = Planned(0, 0, Repeat(), START + HOUR)
    assert expected(one_off, START, [START], [], START + 30 * HOUR).dues == [START + HOUR]
    assert expected(one_off, START, [START], [], START + HOUR / 2).dues == []
    every = Planned(1, 0, Repeat("every_n_minutes", 120), START + HOUR)
    want = expected(every, START, [START], [], START + 7 * HOUR)
    assert want.dues == [START + HOUR, START + 3 * HOUR, START + 5 * HOUR, START + 7 * HOUR]
    assert want.asked is None


def test_after_three_silent_days_it_asks_and_without_an_answer_stops() -> None:
    last = START - 25 * HOUR
    daily = Planned(2, 4, Repeat("daily"), START + 2 * HOUR)
    want = expected(daily, last, [last], [], START + 72 * HOUR)
    # Due at +2 h, +26 h, +50 h: the third is 75 hours after the last message.
    assert want.dues == [START + 2 * HOUR, START + 26 * HOUR, START + 50 * HOUR]
    assert want.asked == START + 50 * HOUR
    assert want.stops_at == START + 62 * HOUR


def test_a_yes_goes_on_from_the_next_occurrence_after_the_answer() -> None:
    last = START - 25 * HOUR
    every = Planned(3, 4, Repeat("every_n_minutes", 120), START + HOUR)
    asked = START + 47 * HOUR  # the first at least 72 hours after the last message
    press = asked + timedelta(minutes=1)
    want = expected(every, last, [last, press], [press], START + 53 * HOUR)
    assert want.asked is None and want.stops_at is None
    assert asked in want.dues
    assert want.dues[-4:] == [asked, START + 49 * HOUR, START + 51 * HOUR, START + 53 * HOUR]
    assert near(press, want.boundaries)


def test_a_one_off_is_never_asked_about() -> None:
    last = START - 25 * HOUR
    one_off = Planned(4, 4, Repeat(), START + 60 * HOUR)
    want = expected(one_off, last, [last], [], START + 72 * HOUR)
    assert want.dues == [START + 60 * HOUR] and want.asked is None
