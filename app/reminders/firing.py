"""Firing reminders: one job per occurrence, and each occurrence fires once.

A job's work happens in its ``finish`` step, which commits together with the job's
completion (``app/scheduler/jobs_loop.py``). There, with the reminder row locked:

1. the occurrence is checked to still be the current one (an update or a cancel
   leaves the old job with nothing to do);
2. the occurrence row is written; it is unique per reminder and time, so a job that
   runs twice (a crash after the commit, two workers) adds nothing the second time;
3. a ``reminder_due`` inbox event is added for the chat worker, unless the occurrence
   is so late that it counts as missed;
4. for a repeat, the next occurrence after now is stored and its job scheduled.

The chat worker then sends the reminder with the usual send protocol.
"""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, cast

import asyncpg

from app.core import crash_points
from app.core.logging import get_logger
from app.db.pool import Connection
from app.db.repos import events, jobs, reminders
from app.db.repos.jobs import Job
from app.db.repos.reminders import Outcome, Reminder
from app.reminders.schedule import next_after
from app.scheduler.jobs_loop import Finish

logger = get_logger("reminders.firing")

REMINDER_JOB = "reminder"
ANSWER_JOB = "reminder_answer"  # the end of the wait for Yes or No
DUE_EVENT = "reminder_due"
LATE_NOTE_AFTER = timedelta(minutes=5)  # later than this, the message says it is late


@dataclass(frozen=True)
class FiringRules:
    late_limit: timedelta = timedelta(hours=6)  # later than this, an occurrence is missed
    # A repeat that the user has not written for this long asks whether to go on, and
    # stops if no answer comes within ``answer_time``.
    silence: timedelta = timedelta(days=3)
    answer_time: timedelta = timedelta(hours=12)
    # The approved template that asks; empty until Meta approves it, and then a silent
    # repeat stops without asking (and the user is told when they next write).
    check_template: str = ""


def job_key(reminder_id: int, due_at: datetime, *, snoozed: bool = False) -> str:
    """The key of an occurrence's job: one open job per occurrence."""
    kind = "snooze:" if snoozed else ""
    return f"reminder:{reminder_id}:{kind}{int(due_at.timestamp())}"


async def schedule_occurrence(
    conn: Connection, reminder: Reminder, due_at: datetime, *, snoozed: bool = False
) -> None:
    """Schedule the job of one occurrence (a no-op if it is scheduled already)."""
    await jobs.schedule(
        conn,
        kind=REMINDER_JOB,
        at=due_at,
        user_id=reminder.user_id,
        payload={"reminder_id": reminder.id, "due_at": due_at.isoformat(), "snoozed": snoozed},
        dedupe_key=job_key(reminder.id, due_at, snoozed=snoozed),
    )


async def cancel_occurrence(conn: Connection, reminder: Reminder) -> None:
    """Drop the pending job of the reminder's next occurrence, if it has one."""
    if reminder.next_at is not None:
        await jobs.cancel_pending(conn, job_key(reminder.id, reminder.next_at))


async def snooze(conn: Connection, reminder: Reminder, when: datetime) -> None:
    """Remind once more at ``when``.

    A repeat keeps its own schedule and gets one extra occurrence. A one-off has fired
    and is finished, so it is reopened for ``when``: it shows in the list, it can be
    cancelled, and it finishes again when it fires. (Seen on 11 December 2026: a
    snoozed one-off sent its second reminder, but "what reminders do I have?" said
    there were none.) A second snooze replaces the first.
    """
    if reminder.repeat.repeats:
        await schedule_occurrence(conn, reminder, when, snoozed=True)
        return
    await cancel_occurrence(conn, reminder)
    await reminders.set_next(conn, reminder.id, when, status="active")
    await schedule_occurrence(conn, replace(reminder, next_at=when), when)


async def reminder_job(pool: asyncpg.Pool, job: Job, *, rules: FiringRules) -> Finish:
    """The handler of a reminder job: all of its work is in the finish step."""

    async def finish(conn: Connection) -> None:
        await fire(conn, job.payload or {}, rules)

    return finish


async def fire(conn: Connection, payload: dict[str, Any], rules: FiringRules) -> None:
    """Fire one occurrence, in the transaction that completes its job."""
    reminder = await reminders.get(conn, int(payload["reminder_id"]), lock=True)
    if reminder is None:
        return  # deleted with its user
    due_at = datetime.fromisoformat(payload["due_at"])
    snoozed = bool(payload.get("snoozed", False))
    if snoozed:
        if reminder.status in ("cancelled", "stopped", "asking"):
            return
    elif reminder.status != "active" or reminder.next_at != due_at:
        return  # updated, cancelled or stopped since the job was scheduled

    now = cast(datetime, await conn.fetchval("SELECT now()"))  # the database's clock
    lateness = now - due_at
    outcome: Outcome = "due"
    if lateness > rules.late_limit:
        outcome = "missed"
    elif lateness > LATE_NOTE_AFTER:
        outcome = "late"
    if outcome != "missed" and not snoozed and await _silent(conn, reminder, now, rules):
        await ask_or_stop(conn, reminder, due_at, now, rules)
        return
    occurrence = await reminders.add_occurrence(
        conn,
        reminder_id=reminder.id,
        user_id=reminder.user_id,
        due_at=due_at,
        outcome=outcome,
        snoozed=snoozed,
    )
    if occurrence is None:
        return  # fired before: everything below was done then
    if outcome != "missed":
        await events.insert(
            conn,
            user_id=reminder.user_id,
            kind=DUE_EVENT,
            payload={"occurrence_id": occurrence.id},
            dedupe_key=f"occurrence:{occurrence.id}",
        )
        crash_points.reached("in_reminder_fire")  # written, not committed
    logger.info(
        "Reminder %s: occurrence %s %s (%.0f s after its time)",
        reminder.id,
        occurrence.id,
        outcome,
        lateness.total_seconds(),
    )
    if not snoozed:
        await advance(conn, reminder, now)


async def _silent(conn: Connection, reminder: Reminder, now: datetime, rules: FiringRules) -> bool:
    """Whether a repeat has gone ``rules.silence`` without any message from the user (a
    button press counts as a message)."""
    if not reminder.repeat.repeats:
        return False
    last = await conn.fetchval(
        "SELECT last_user_message_at FROM conversations WHERE user_id = $1", reminder.user_id
    )
    return now - max(last or reminder.created_at, reminder.created_at) >= rules.silence


def answer_key(occurrence_id: int) -> str:
    return f"reminder-answer:{occurrence_id}"


async def ask_or_stop(
    conn: Connection, reminder: Reminder, due_at: datetime, now: datetime, rules: FiringRules
) -> None:
    """The user has been silent: this occurrence asks whether to go on (Yes / No), and
    nothing more is sent until the answer, or for ``rules.answer_time``. Without an
    approved template there is no way to ask, so the reminder stops at once."""
    if not rules.check_template:
        await reminders.stop(conn, reminder.id, "no_answer")
        logger.info("Reminder %s stopped: no answer possible without the template", reminder.id)
        return
    occurrence = await reminders.add_occurrence(
        conn, reminder_id=reminder.id, user_id=reminder.user_id, due_at=due_at, outcome="asked"
    )
    if occurrence is None:
        return  # asked before
    await events.insert(
        conn,
        user_id=reminder.user_id,
        kind=DUE_EVENT,
        payload={"occurrence_id": occurrence.id, "check_template": rules.check_template},
        dedupe_key=f"occurrence:{occurrence.id}",
    )
    until = now + rules.answer_time
    await reminders.start_asking(conn, reminder.id, until)
    await jobs.schedule(
        conn,
        kind=ANSWER_JOB,
        at=until,
        user_id=reminder.user_id,
        payload={"reminder_id": reminder.id, "occurrence_id": occurrence.id},
        dedupe_key=answer_key(occurrence.id),
    )
    logger.info("Reminder %s: occurrence %s asks whether to go on", reminder.id, occurrence.id)


async def answer_job(pool: asyncpg.Pool, job: Job) -> Finish:
    """The handler of the answer deadline: a reminder still asking stops."""

    async def finish(conn: Connection) -> None:
        payload = job.payload or {}
        reminder = await reminders.get(conn, int(payload["reminder_id"]), lock=True)
        if reminder is not None and reminder.status == "asking":
            await reminders.stop(conn, reminder.id, "no_answer")
            logger.info("Reminder %s stopped: no answer", reminder.id)

    return finish


async def go_on(conn: Connection, reminder: Reminder, occurrence_id: int, now: datetime) -> None:
    """Yes: the reminder goes on from its next occurrence after now."""
    await jobs.cancel_pending(conn, answer_key(occurrence_id))
    await reminders.reschedule(
        conn,
        reminder.id,
        text=reminder.text,
        first_local=reminder.first_local,
        repeat=reminder.repeat,
        next_at=None,
        status="active",
    )
    await advance(conn, reminder, now)


async def advance(conn: Connection, reminder: Reminder, now: datetime) -> None:
    """After an occurrence: store and schedule the next one, or finish a one-off.

    The next occurrence is the first after now, so occurrences missed while the PC
    was off are skipped, not sent in a burst.
    """
    upcoming = next_after(reminder.first_local, reminder.repeat, reminder.timezone, now)
    if upcoming is None:
        await reminders.set_next(conn, reminder.id, None, status="finished")
        return
    await reminders.set_next(conn, reminder.id, upcoming, status="active")
    await schedule_occurrence(conn, reminder, upcoming)
