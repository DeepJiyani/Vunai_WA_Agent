"""The reminder tools: ``set_reminder``, ``list_reminders``, ``update_reminder``,
``cancel_reminder`` and ``snooze_reminder``.

The model reads "kal savare 8 vage" against the date and time in its prompt and passes
a local date and time; code only checks it (``app/reminders/schedule.py``). Each WRITE
changes the reminder and its jobs in the fenced transaction that settles its journal
row, so a reminder is never set twice and never left without its job.
"""

from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agent.registry import NoArgs, Report, Tool, ToolContext, ToolOutput, ToolRefused
from app.db.pool import Connection
from app.db.repos import reminders
from app.db.repos.reminders import Reminder
from app.reminders.firing import cancel_occurrence, schedule_occurrence, snooze
from app.reminders.heard import unclear
from app.reminders.schedule import (
    Repeat,
    RepeatKind,
    ScheduleError,
    check_first,
    check_repeat,
    clock,
    describe,
    describe_repeat,
    next_after,
    parse_local,
)

MAX_REMINDERS_PER_USER = 100  # open ones (active or asking)
MIN_SNOOZE, MAX_SNOOZE = 5, 1440  # minutes

AT = (
    "The local date and time in the user's time zone, as YYYY-MM-DD HH:MM on the 24-hour "
    "clock, read from the date and time in your instructions ('kal savare 8' is tomorrow "
    "at 08:00; 9:30 PM is 21:30)."
)
REPEAT = (
    "none (once), daily, weekdays (Monday to Friday), weekly (on 'days'), monthly (on the "
    "day of 'at'), every_n_days (every 'every' days), every_n_minutes (every 'every' "
    "minutes, at least 15; every 8 hours is 480)."
)


def _shown(reminder: Reminder) -> dict[str, Any]:
    return {
        "id": reminder.id,
        "text": reminder.text,
        "status": reminder.status,
        "next": describe(reminder.next_at, reminder.timezone) if reminder.next_at else None,
        "repeat": describe_repeat(reminder.repeat, reminder.first_local),
    }


def _refused(error: ScheduleError) -> ToolRefused:
    return ToolRefused(error.code, f"{error.detail} Nothing was set; ask the user.")


class SetArgs(BaseModel):
    text: str = Field(
        description="What to remind about, short, in the user's own language and script.",
        min_length=1,
        max_length=200,
    )
    at: str = Field(description=AT)
    heard: str = Field(
        description="The words of the user's message that give the time, copied exactly "
        "('kal savare 8 vage', 'in 2 hours', 'every Sunday at 6 pm').",
        min_length=1,
        max_length=120,
    )
    repeat: Literal[
        "none", "daily", "weekdays", "weekly", "monthly", "every_n_days", "every_n_minutes"
    ] = Field(default="none", description=REPEAT)
    every: int | None = Field(default=None, description="N for every_n_days or every_n_minutes.")
    days: list[int] | None = Field(
        default=None, description="For weekly: weekdays, 1 = Monday to 7 = Sunday."
    )


def _rule(
    kind: RepeatKind, every: int | None, days: list[int] | None, first_local: datetime
) -> Repeat:
    """A repeat rule from the arguments, checked."""
    if kind == "every_n_days" and every == 7:  # the same as weekly, said the usual way
        kind, every, days = "weekly", None, [first_local.isoweekday()]
    try:
        return check_repeat(Repeat(kind, every, tuple(days or ())), first_local)
    except ScheduleError as error:
        raise _refused(error) from error


class SetReminder(Tool[SetArgs]):
    name = "set_reminder"
    description = (
        "Set a reminder, once or repeating. Use it when the user asks to be reminded. If "
        "the day or the time is not clear (no hour, or 'evening' without a time, or a time "
        "that has passed today), ask first and do not guess."
    )
    args = SetArgs
    risk = "WRITE"
    transactional = True
    timeout_s = 5.0

    def redact(self, args: SetArgs) -> dict[str, Any]:
        return {
            "at": args.at,
            "repeat": args.repeat,
            "every": args.every,
            "days": args.days,
            "chars": len(args.text),
        }

    def summary(self, args: SetArgs, timezone: str) -> str:
        try:
            first_local = parse_local(args.at)
            when = f"{first_local:%A} {first_local.day} {first_local:%B %Y}, {first_local:%H:%M}"
            repeat = describe_repeat(
                _rule(args.repeat, args.every, args.days, first_local), first_local
            )
        except ToolRefused:
            when, repeat = args.at, args.repeat
        return f"Set a reminder: {' '.join(args.text.split())}, {when} ({repeat})"

    async def apply(self, conn: Connection, ctx: ToolContext, args: SetArgs) -> ToolOutput:
        try:
            first_local = parse_local(args.at)
            # The time may have been said just before ("search ... and remind me at 8 AM",
            # then "yes, set it"): the user's own earlier messages count as heard.
            problem = None
            if not ctx.approved:  # the user approved this exact time: no words to check
                problem = unclear(
                    args.heard,
                    f"{ctx.earlier_text}\n{ctx.user_text}",
                    local_date=first_local.date(),
                    today=ctx.now.date(),
                )
            if problem is not None:
                raise ToolRefused(problem.code, problem.detail)
            first = check_first(first_local, ctx.timezone, ctx.now)
        except ScheduleError as error:
            raise _refused(error) from error
        rule = _rule(args.repeat, args.every, args.days, first_local)
        if await reminders.count_open(conn, ctx.user_id) >= MAX_REMINDERS_PER_USER:
            raise ToolRefused(
                "too_many",
                f"The user has {MAX_REMINDERS_PER_USER} reminders already. Nothing was set; "
                "they can cancel some.",
            )
        text = " ".join(args.text.split())
        reminder = await reminders.add(
            conn,
            user_id=ctx.user_id,
            text=text,
            timezone=ctx.timezone,
            first_local=first_local,
            repeat=rule,
            next_at=first,
            tool_key=ctx.key,
        )
        await schedule_occurrence(conn, reminder, first)
        when = describe(first, ctx.timezone)
        shown = _shown(reminder)
        return ToolOutput(
            payload={"set": True, **shown},
            digest_line=f"Reminder {reminder.id} set: {text}, {when} ({shown['repeat']})",
            report=Report("reminder_set", f"{text}, {when}"),
            checkable=(clock(first, ctx.timezone), when),
        )


class ListReminders(Tool[NoArgs]):
    name = "list_reminders"
    description = (
        "List the user's reminders with their IDs, next time and repeat; stopped ones too "
        "(they can be restarted with update_reminder). Use it to find an ID first."
    )
    args = NoArgs
    risk = "READ"
    timeout_s = 5.0

    async def run(self, ctx: ToolContext, args: NoArgs) -> ToolOutput:
        async with ctx.pool.acquire() as conn:
            found = await reminders.list_for_user(conn, ctx.user_id)
        shown = [_shown(reminder) for reminder in found[:30]]
        payload: dict[str, Any] = {"reminders": shown, "total": len(found)}
        if not found:
            payload["note"] = "The user has no reminders."
        checkable = tuple(item["next"] for item in shown if item["next"])
        return ToolOutput(payload=payload, checkable=checkable)


class UpdateArgs(BaseModel):
    id: int = Field(description="The reminder's ID, from list_reminders.")
    text: str | None = Field(default=None, min_length=1, max_length=200)
    at: str | None = Field(default=None, description=f"A new time. {AT}")
    repeat: (
        Literal["none", "daily", "weekdays", "weekly", "monthly", "every_n_days", "every_n_minutes"]
        | None
    ) = Field(default=None, description=REPEAT)
    every: int | None = None
    days: list[int] | None = None


class UpdateReminder(Tool[UpdateArgs]):
    name = "update_reminder"
    description = (
        "Change a reminder's text, time or repeat, or restart a stopped one (give only the "
        "ID to restart it as it was). Fields you leave out stay as they are."
    )
    args = UpdateArgs
    risk = "WRITE"
    transactional = True
    timeout_s = 5.0

    def redact(self, args: UpdateArgs) -> dict[str, Any]:
        return {"id": args.id, "at": args.at, "repeat": args.repeat}

    def summary(self, args: UpdateArgs, timezone: str) -> str:
        changes = [
            f"{name}: {value}"
            for name, value in (("text", args.text), ("time", args.at), ("repeat", args.repeat))
            if value is not None
        ]
        return f"Change reminder {args.id}" + (f" ({', '.join(changes)})" if changes else "")

    async def apply(self, conn: Connection, ctx: ToolContext, args: UpdateArgs) -> ToolOutput:
        old = await reminders.get(conn, args.id, user_id=ctx.user_id, lock=True)
        if old is None or old.status == "cancelled":
            raise ToolRefused("not_found", "No such reminder. Look it up with list_reminders.")
        first_local = old.first_local
        try:
            if args.at is not None:
                first_local = parse_local(args.at)
                check_first(first_local, old.timezone, ctx.now)
        except ScheduleError as error:
            raise _refused(error) from error
        rule = old.repeat
        if args.repeat is not None:
            rule = _rule(args.repeat, args.every, args.days, first_local)
        upcoming = next_after(first_local, rule, old.timezone, ctx.now)
        if upcoming is None:
            raise ToolRefused(
                "in_the_past", "Its time has passed. Ask the user for a new time; nothing changed."
            )
        text = " ".join(args.text.split()) if args.text else old.text
        await cancel_occurrence(conn, old)
        await reminders.reschedule(
            conn,
            old.id,
            text=text,
            first_local=first_local,
            repeat=rule,
            next_at=upcoming,
            status="active",
        )
        new = await reminders.get(conn, old.id)
        assert new is not None
        await schedule_occurrence(conn, new, upcoming)
        when = describe(upcoming, old.timezone)
        return ToolOutput(
            payload={"changed": True, **_shown(new)},
            digest_line=f"Reminder {old.id} changed: {text}, next {when}",
            report=Report("reminder_set", f"{text}, {when}"),
            checkable=(clock(upcoming, old.timezone), when),
        )


class CancelArgs(BaseModel):
    ids: list[int] = Field(
        description="The IDs of the reminders to cancel, from list_reminders.",
        min_length=1,
        max_length=20,
    )


class CancelReminder(Tool[CancelArgs]):
    name = "cancel_reminder"
    description = (
        "Cancel reminders for good. Use it only when the user asks to cancel or stop a "
        "reminder; find the IDs first with list_reminders."
    )
    args = CancelArgs
    risk = "WRITE"
    transactional = True
    timeout_s = 5.0

    def redact(self, args: CancelArgs) -> dict[str, Any]:
        return {"ids": args.ids}

    def summary(self, args: CancelArgs, timezone: str) -> str:
        return f"Cancel reminder(s) {', '.join(str(i) for i in args.ids)}"

    async def apply(self, conn: Connection, ctx: ToolContext, args: CancelArgs) -> ToolOutput:
        ids = list(dict.fromkeys(args.ids))
        before = [
            found
            for found in [await reminders.get(conn, i, user_id=ctx.user_id, lock=True) for i in ids]
            if found is not None
        ]
        for reminder in before:
            await cancel_occurrence(conn, reminder)
        cancelled = await reminders.cancel(conn, ctx.user_id, ids)
        if not cancelled:
            raise ToolRefused(
                "not_found", "No open reminder has these IDs, so nothing was cancelled."
            )
        texts = "; ".join(reminder.text for reminder in cancelled)
        done = {reminder.id for reminder in cancelled}
        return ToolOutput(
            payload={
                "cancelled": [{"id": r.id, "text": r.text} for r in cancelled],
                "not_found": [i for i in ids if i not in done],
            },
            digest_line=f"Reminders cancelled: {texts}",
            report=Report("reminder_cancelled", texts),
        )


class SnoozeArgs(BaseModel):
    id: int = Field(description="The reminder's ID.")
    minutes: int = Field(
        ge=MIN_SNOOZE, le=MAX_SNOOZE, description="Remind again in this many minutes."
    )


class SnoozeReminder(Tool[SnoozeArgs]):
    name = "snooze_reminder"
    description = (
        "Remind once more after some minutes (for example 'remind me again in an hour'). A "
        "repeating reminder keeps its own schedule as well."
    )
    args = SnoozeArgs
    risk = "WRITE"
    transactional = True
    timeout_s = 5.0

    def redact(self, args: SnoozeArgs) -> dict[str, Any]:
        return {"id": args.id, "minutes": args.minutes}

    def summary(self, args: SnoozeArgs, timezone: str) -> str:
        return f"Remind again about reminder {args.id} in {args.minutes} minutes"

    async def apply(self, conn: Connection, ctx: ToolContext, args: SnoozeArgs) -> ToolOutput:
        reminder = await reminders.get(conn, args.id, user_id=ctx.user_id, lock=True)
        if reminder is None or reminder.status in ("cancelled", "stopped"):
            raise ToolRefused("not_found", "No such active reminder; nothing was snoozed.")
        when = ctx.now.replace(second=0, microsecond=0) + timedelta(minutes=args.minutes)
        await snooze(conn, reminder, when)
        written = describe(when, reminder.timezone)
        return ToolOutput(
            payload={"snoozed": True, "id": reminder.id, "text": reminder.text, "at": written},
            digest_line=f"Reminder {reminder.id} snoozed to {written}",
            report=Report("reminder_set", f"{reminder.text}, {written}"),
            checkable=(clock(when, reminder.timezone), written),
        )
