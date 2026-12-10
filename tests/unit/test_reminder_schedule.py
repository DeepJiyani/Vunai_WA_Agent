"""U1: repeat rules and occurrences of reminders."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.reminders.schedule import (
    Repeat,
    ScheduleError,
    check_first,
    check_repeat,
    clock,
    describe,
    describe_repeat,
    next_after,
    parse_local,
    to_utc,
)

IST = "Asia/Kolkata"
NY = "America/New_York"
# Thursday 10 December 2026, 7:30 PM in India.
NOW = datetime(2026, 12, 10, 14, 0, tzinfo=UTC)


def local(text: str) -> datetime:
    return parse_local(text)


def ist(text: str) -> datetime:
    """A moment given as Indian wall time."""
    return to_utc(local(text), IST)


def occurrences(
    first: str, repeat: Repeat, after: datetime, count: int, tz: str = IST
) -> list[str]:
    """The next ``count`` occurrences after ``after``, as local wall times."""
    found: list[str] = []
    first_local = local(first)
    rule = check_repeat(repeat, first_local)
    moment = after
    for _ in range(count):
        nxt = next_after(first_local, rule, tz, moment)
        assert nxt is not None
        found.append(f"{nxt.astimezone(ZoneInfo(tz)):%a %Y-%m-%d %H:%M}")
        moment = nxt
    return found


# --- parsing and checking ----------------------------------------------------------


@pytest.mark.parametrize("text", ["2026-12-11 08:00", "2026-12-11T08:00", " 2026-12-11  08:00 "])
def test_a_local_time_is_read(text: str) -> None:
    assert parse_local(text) == datetime(2026, 12, 11, 8, 0)


@pytest.mark.parametrize("text", ["kal 8 vage", "2026-02-30 08:00", "2026-12-11 25:00", ""])
def test_anything_else_is_refused(text: str) -> None:
    with pytest.raises(ScheduleError) as refused:
        parse_local(text)
    assert refused.value.code == "invalid_time"


def test_india_is_five_and_a_half_hours_ahead() -> None:
    assert to_utc(local("2026-12-11 08:00"), IST) == datetime(2026, 12, 11, 2, 30, tzinfo=UTC)


def test_the_first_occurrence_must_be_ahead_and_within_a_year() -> None:
    assert check_first(local("2026-12-11 08:00"), IST, NOW) == ist("2026-12-11 08:00")
    for when, code in [
        ("2026-12-10 19:00", "in_the_past"),
        ("2026-12-10 19:30", "in_the_past"),  # now, not a minute ahead
        ("2028-01-01 09:00", "too_far"),
    ]:
        with pytest.raises(ScheduleError) as refused:
            check_first(local(when), IST, NOW)
        assert refused.value.code == code


@pytest.mark.parametrize(
    ("repeat", "code"),
    [
        (Repeat("every_n_minutes", 10), "too_often"),
        (Repeat("every_n_minutes", None), "invalid_repeat"),
        (Repeat("every_n_days", 0), "invalid_repeat"),
        (Repeat("every_n_days", 400), "invalid_repeat"),
        (Repeat("weekly", None, (0,)), "invalid_repeat"),
        (Repeat("yearly"), "invalid_repeat"),  # type: ignore[arg-type]
    ],
)
def test_impossible_or_too_frequent_repeats_are_refused(repeat: Repeat, code: str) -> None:
    with pytest.raises(ScheduleError) as refused:
        check_repeat(repeat, local("2026-12-11 08:00"))
    assert refused.value.code == code


def test_weekly_without_days_repeats_on_the_first_weekday() -> None:
    assert check_repeat(Repeat("weekly"), local("2026-12-11 08:00")).days == (5,)  # Friday
    assert check_repeat(Repeat("weekly", None, (4, 1, 4)), local("2026-12-11 08:00")).days == (1, 4)


# --- occurrences ---------------------------------------------------------------------


def test_a_one_off_has_one_occurrence() -> None:
    first = local("2026-12-11 08:00")
    assert next_after(first, Repeat(), IST, NOW) == ist("2026-12-11 08:00")
    assert next_after(first, Repeat(), IST, ist("2026-12-11 08:00")) is None


def test_daily_keeps_the_time_of_day() -> None:
    assert occurrences("2026-12-11 08:00", Repeat("daily"), NOW, 3) == [
        "Fri 2026-12-11 08:00",
        "Sat 2026-12-12 08:00",
        "Sun 2026-12-13 08:00",
    ]


def test_daily_after_a_long_gap_gives_the_next_one_only() -> None:
    later = ist("2027-01-20 09:00")
    assert occurrences("2026-12-11 08:00", Repeat("daily"), later, 1) == ["Thu 2027-01-21 08:00"]


def test_weekdays_skip_the_weekend() -> None:
    assert occurrences("2026-12-11 09:00", Repeat("weekdays"), NOW, 3) == [
        "Fri 2026-12-11 09:00",
        "Mon 2026-12-14 09:00",
        "Tue 2026-12-15 09:00",
    ]


def test_weekly_on_chosen_days() -> None:
    rule = Repeat("weekly", None, (1, 4))  # Monday and Thursday
    assert occurrences("2026-12-14 18:00", rule, NOW, 4) == [
        "Mon 2026-12-14 18:00",
        "Thu 2026-12-17 18:00",
        "Mon 2026-12-21 18:00",
        "Thu 2026-12-24 18:00",
    ]


def test_monthly_on_the_31st_falls_on_the_last_day_of_short_months() -> None:
    assert occurrences("2027-01-31 10:00", Repeat("monthly"), NOW, 4) == [
        "Sun 2027-01-31 10:00",
        "Sun 2027-02-28 10:00",
        "Wed 2027-03-31 10:00",
        "Fri 2027-04-30 10:00",
    ]


def test_monthly_on_the_29th_in_a_leap_year() -> None:
    after = ist("2028-01-30 00:00")
    assert occurrences("2027-12-29 07:00", Repeat("monthly"), after, 2) == [
        "Tue 2028-02-29 07:00",
        "Wed 2028-03-29 07:00",
    ]


def test_every_n_days_counts_from_the_first_day() -> None:
    later = ist("2026-12-16 12:00")
    assert occurrences("2026-12-11 08:00", Repeat("every_n_days", 3), later, 2) == [
        "Thu 2026-12-17 08:00",
        "Sun 2026-12-20 08:00",
    ]


def test_every_n_minutes_is_real_time_from_the_first() -> None:
    assert occurrences("2026-12-10 20:00", Repeat("every_n_minutes", 8 * 60), NOW, 3) == [
        "Thu 2026-12-10 20:00",
        "Fri 2026-12-11 04:00",
        "Fri 2026-12-11 12:00",
    ]
    later = ist("2026-12-11 05:00")
    assert occurrences("2026-12-10 20:00", Repeat("every_n_minutes", 30), later, 1) == [
        "Fri 2026-12-11 05:30"
    ]


def test_daily_keeps_the_wall_time_across_summer_time() -> None:
    after = to_utc(local("2027-03-12 10:00"), NY)
    assert occurrences("2027-03-01 08:00", Repeat("daily"), after, 3, NY) == [
        "Sat 2027-03-13 08:00",
        "Sun 2027-03-14 08:00",  # the clocks went forward that night
        "Mon 2027-03-15 08:00",
    ]


def test_a_time_in_the_spring_gap_moves_forward() -> None:
    # 2:30 AM does not exist in New York on 14 March 2027.
    moment = to_utc(local("2027-03-14 02:30"), NY)
    assert f"{moment.astimezone(ZoneInfo(NY)):%H:%M}" == "03:30"


# --- words for the model -----------------------------------------------------------


def test_times_and_rules_in_words() -> None:
    moment = ist("2026-12-11 08:00")
    assert describe(moment, IST) == "Friday, 11 December 2026, 8:00 AM"
    assert clock(moment + timedelta(hours=10, minutes=40), IST) == "6:40 PM"
    first = local("2026-12-11 08:00")
    assert describe_repeat(Repeat("daily"), first) == "every day at 8:00 AM"
    assert describe_repeat(Repeat("weekly", None, (1, 4)), first) == (
        "every week on Monday, Thursday at 8:00 AM"
    )
    assert describe_repeat(Repeat("every_n_minutes", 480), first) == "every 8 hours"
    assert describe_repeat(Repeat("every_n_minutes", 90), first) == "every 90 minutes"
    assert describe_repeat(Repeat(), first) == "once"
