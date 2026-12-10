"""When a reminder is due: repeat rules and occurrences, as pure functions.

A reminder starts at a local date and time in the user's time zone (``first_local``,
without a zone). Rules that repeat by the calendar (daily, weekdays, weekly, monthly,
every N days) keep that local time of day, so "every day at 8:00" stays at 8:00 also
across a change of daylight saving time. "Every N minutes" is a fixed interval of real
time from the first occurrence.

Code does no language parsing: the model turns "kal savare 8 vage" into
``2026-12-11 08:00``, and these functions check that the value is valid, in the
future, not too far ahead and not too often.
"""

import calendar
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Literal, get_args
from zoneinfo import ZoneInfo

RepeatKind = Literal[
    "none", "daily", "weekdays", "weekly", "monthly", "every_n_days", "every_n_minutes"
]
REPEAT_KINDS: tuple[RepeatKind, ...] = get_args(RepeatKind)

MIN_INTERVAL = timedelta(minutes=15)  # between two occurrences of one reminder
MIN_LEAD = timedelta(minutes=1)  # the first occurrence is at least this far ahead
MAX_AHEAD = timedelta(days=366)  # and at most this far
MAX_EVERY_DAYS = 365
MAX_EVERY_MINUTES = 7 * 24 * 60  # every N minutes: up to a week; longer is "every N days"
LOCAL_FORMATS = ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M")
WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


class ScheduleError(ValueError):
    """A time or a repeat rule that cannot be used; ``code`` says why, for the model."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Repeat:
    """How a reminder repeats. ``every`` is N for the every_n_* kinds; ``days`` are
    ISO weekdays (1 = Monday) for weekly."""

    kind: RepeatKind = "none"
    every: int | None = None
    days: tuple[int, ...] = field(default=())

    @property
    def repeats(self) -> bool:
        return self.kind != "none"


def parse_local(text: str) -> datetime:
    """A local date and time without a zone, from ``YYYY-MM-DD HH:MM``.

    Raises:
        ScheduleError: it is not in that form, or not a real date and time.
    """
    value = " ".join(text.split())
    for form in LOCAL_FORMATS:
        try:
            return datetime.strptime(value, form)
        except ValueError:
            continue
    raise ScheduleError(
        "invalid_time", f"'{text}' is not a date and time in the form YYYY-MM-DD HH:MM."
    )


def to_utc(local: datetime, timezone: str) -> datetime:
    """A local wall time in ``timezone`` as a moment in UTC.

    A wall time that does not exist (skipped by a change to summer time) moves forward
    by the gap; one that exists twice takes the first.
    """
    # fold=0 takes the offset from before a change: in a gap that lands after it (the
    # time moves forward), and of a time that exists twice it is the first.
    return local.replace(tzinfo=ZoneInfo(timezone), fold=0).astimezone(UTC)


def to_local(moment: datetime, timezone: str) -> datetime:
    """A moment as wall time in ``timezone``, without the zone."""
    return moment.astimezone(ZoneInfo(timezone)).replace(tzinfo=None)


def check_repeat(repeat: Repeat, first_local: datetime) -> Repeat:
    """The rule made complete and checked.

    Weekly without days repeats on the weekday of the first occurrence.

    Raises:
        ScheduleError: an unknown kind, a missing or impossible N, too often.
    """
    if repeat.kind not in REPEAT_KINDS:
        raise ScheduleError("invalid_repeat", f"Unknown repeat '{repeat.kind}'.")
    if repeat.kind in ("every_n_days", "every_n_minutes"):
        limit = MAX_EVERY_DAYS if repeat.kind == "every_n_days" else MAX_EVERY_MINUTES
        if repeat.every is None or not 1 <= repeat.every <= limit:
            raise ScheduleError(
                "invalid_repeat", f"{repeat.kind} needs 'every' between 1 and {limit}."
            )
        if repeat.kind == "every_n_minutes" and repeat.every < MIN_INTERVAL.seconds // 60:
            raise ScheduleError("too_often", "A reminder can repeat at most every 15 minutes.")
        return Repeat(repeat.kind, repeat.every)
    if repeat.kind == "weekly":
        days = tuple(sorted(set(repeat.days))) or (first_local.isoweekday(),)
        if any(not 1 <= day <= 7 for day in days):
            raise ScheduleError("invalid_repeat", "Weekdays are 1 (Monday) to 7 (Sunday).")
        return Repeat("weekly", None, days)
    return Repeat(repeat.kind)


def check_first(first_local: datetime, timezone: str, now: datetime) -> datetime:
    """The first occurrence in UTC, if it is at least a minute and at most a year ahead.

    Raises:
        ScheduleError: in the past, too soon, or too far ahead.
    """
    first = to_utc(first_local, timezone)
    if first < now + MIN_LEAD:
        # The model sometimes writes 9:30 PM as 09:30: say the time now and the clock,
        # so it can call again with the right time instead of giving up.
        raise ScheduleError(
            "in_the_past",
            f"{describe(first, timezone)} has already passed or is less than a minute away; "
            f"it is now {describe(now, timezone)}. The time is on the 24-hour clock "
            "(9:30 PM is 21:30). If the user meant a later time, call again with it; "
            "otherwise ask them.",
        )
    if first > now + MAX_AHEAD:
        raise ScheduleError("too_far", "A reminder can be at most a year ahead.")
    return first


def next_after(
    first_local: datetime, repeat: Repeat, timezone: str, after: datetime
) -> datetime | None:
    """The first occurrence strictly after ``after`` (an aware moment), in UTC; None
    if there is none (a one-off that is past)."""
    first = to_utc(first_local, timezone)
    if first > after:
        return first
    if repeat.kind == "none":
        return None
    if repeat.kind == "every_n_minutes":
        assert repeat.every is not None
        step = timedelta(minutes=repeat.every)
        return first + step * ((after - first) // step + 1)
    start = max(first_local.date(), to_local(after, timezone).date())
    for day in _local_days(first_local.date(), repeat, start):
        moment = to_utc(datetime.combine(day, first_local.time()), timezone)
        if moment > after:
            return moment
    return None  # not reached: every rule has a day within a few years


def _local_days(first: date, repeat: Repeat, start: date) -> Iterator[date]:
    """The local dates on which ``repeat`` falls, from ``start`` on (at most ~4 years)."""
    if repeat.kind == "monthly":
        year, month = start.year, start.month
        for _ in range(50):
            last = calendar.monthrange(year, month)[1]
            yield date(year, month, min(first.day, last))
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        return
    if repeat.kind == "every_n_days":
        assert repeat.every is not None
        offset = (start - first).days
        day = first + timedelta(days=-(-offset // repeat.every) * repeat.every)
        for _ in range(1500):
            yield day
            day += timedelta(days=repeat.every)
        return
    day = start
    for _ in range(1500):
        weekday = day.isoweekday()
        if (
            repeat.kind == "daily"
            or (repeat.kind == "weekdays" and weekday <= 5)
            or (repeat.kind == "weekly" and weekday in repeat.days)
        ):
            yield day
        day += timedelta(days=1)


def describe(moment: datetime, timezone: str) -> str:
    """A moment as the user's wall time, e.g. 'Friday, 11 December 2026, 8:00 AM'."""
    local = to_local(moment, timezone)
    hour = local.strftime("%I").lstrip("0")
    return f"{local:%A}, {local.day} {local:%B %Y}, {hour}:{local:%M %p}"


def clock(moment: datetime, timezone: str) -> str:
    """Only the time of day, e.g. '8:00 AM'."""
    local = to_local(moment, timezone)
    return f"{local.strftime('%I').lstrip('0')}:{local:%M %p}"


def describe_repeat(repeat: Repeat, first_local: datetime) -> str:
    """The rule in plain English, for the model: 'every day at 8:00 AM'."""
    at = first_local.strftime("%I:%M %p").lstrip("0")
    match repeat.kind:
        case "none":
            return "once"
        case "daily":
            return f"every day at {at}"
        case "weekdays":
            return f"every weekday (Monday to Friday) at {at}"
        case "weekly":
            names = ", ".join(WEEKDAY_NAMES[day - 1] for day in repeat.days)
            return f"every week on {names} at {at}"
        case "monthly":
            return f"every month on day {first_local.day} at {at}"
        case "every_n_days":
            return f"every {repeat.every} days at {at}"
        case "every_n_minutes":
            assert repeat.every is not None
            hours, minutes = divmod(repeat.every, 60)
            if minutes == 0:
                return f"every {hours} hour{'s' if hours != 1 else ''}"
            return f"every {repeat.every} minutes"
