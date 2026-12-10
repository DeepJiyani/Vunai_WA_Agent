"""The ``reminders`` and ``reminder_occurrences`` tables.

A reminder is written by a tool, in the fenced transaction of the user's turn; its
occurrences are written by the reminder job, in the transaction that completes the
job. ``UNIQUE (reminder_id, due_at)`` is what makes one occurrence fire once.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, cast
from uuid import UUID

import asyncpg

from app.db.pool import Connection
from app.reminders.schedule import Repeat, RepeatKind

Status = Literal["active", "asking", "stopped", "finished", "cancelled"]
Outcome = Literal["due", "late", "missed", "asked"]
StopReason = Literal["no", "no_answer"]
OPEN: tuple[Status, ...] = ("active", "asking")  # may still send something
LISTED: tuple[Status, ...] = ("active", "asking", "stopped")  # what the user sees

_COLUMNS = (
    "id, user_id, text, timezone, first_local, repeat, repeat_every, repeat_days, next_at, "
    "status, ask_until, stopped_at, stop_reason, stop_told_at, created_at"
)
_OCCURRENCE_COLUMNS = "id, reminder_id, user_id, due_at, outcome, snoozed, fired_at, done_at"


@dataclass(frozen=True)
class Reminder:
    id: int
    user_id: int
    text: str
    timezone: str
    first_local: datetime  # without a zone: the user's wall time
    repeat: Repeat
    next_at: datetime | None
    status: Status
    ask_until: datetime | None
    stopped_at: datetime | None
    stop_reason: StopReason | None
    stop_told_at: datetime | None
    created_at: datetime


@dataclass(frozen=True)
class Occurrence:
    id: int
    reminder_id: int
    user_id: int
    due_at: datetime
    outcome: Outcome
    snoozed: bool
    fired_at: datetime
    done_at: datetime | None


def _reminder(row: asyncpg.Record) -> Reminder:
    repeat = Repeat(
        cast(RepeatKind, row["repeat"]),
        row["repeat_every"],
        tuple(row["repeat_days"] or ()),
    )
    return Reminder(
        id=row["id"],
        user_id=row["user_id"],
        text=row["text"],
        timezone=row["timezone"],
        first_local=row["first_local"],
        repeat=repeat,
        next_at=row["next_at"],
        status=cast(Status, row["status"]),
        ask_until=row["ask_until"],
        stopped_at=row["stopped_at"],
        stop_reason=cast(StopReason | None, row["stop_reason"]),
        stop_told_at=row["stop_told_at"],
        created_at=row["created_at"],
    )


def _occurrence(row: Mapping[str, Any]) -> Occurrence:
    values = {column: row[column] for column in _OCCURRENCE_COLUMNS.split(", ")}
    return Occurrence(**{**values, "outcome": cast(Outcome, values["outcome"])})


def _days(repeat: Repeat) -> list[int] | None:
    return list(repeat.days) if repeat.days else None


async def add(
    conn: Connection,
    *,
    user_id: int,
    text: str,
    timezone: str,
    first_local: datetime,
    repeat: Repeat,
    next_at: datetime,
    tool_key: UUID | None = None,
) -> Reminder:
    row = await conn.fetchrow(
        f"""
        INSERT INTO reminders (user_id, text, timezone, first_local, repeat, repeat_every,
                               repeat_days, next_at, tool_key)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
        RETURNING {_COLUMNS}
        """,
        user_id,
        text,
        timezone,
        first_local,
        repeat.kind,
        repeat.every,
        _days(repeat),
        next_at,
        tool_key,
    )
    assert row is not None  # an insert always returns its row
    return _reminder(row)


async def get(
    conn: Connection, reminder_id: int, *, user_id: int | None = None, lock: bool = False
) -> Reminder | None:
    """One reminder; of this user only, when ``user_id`` is given. ``lock`` takes a row
    lock until the transaction ends."""
    row = await conn.fetchrow(
        f"""
        SELECT {_COLUMNS} FROM reminders
        WHERE id = $1 AND ($2::bigint IS NULL OR user_id = $2)
        {"FOR UPDATE" if lock else ""}
        """,
        reminder_id,
        user_id,
    )
    return _reminder(row) if row else None


async def list_for_user(
    conn: Connection, user_id: int, statuses: Sequence[Status] = LISTED
) -> list[Reminder]:
    """The user's reminders with these statuses, the next due first."""
    rows = await conn.fetch(
        f"""
        SELECT {_COLUMNS} FROM reminders
        WHERE user_id = $1 AND status = ANY($2::text[])
        ORDER BY next_at NULLS LAST, id
        """,
        user_id,
        list(statuses),
    )
    return [_reminder(row) for row in rows]


async def count_open(conn: Connection, user_id: int) -> int:
    found = await conn.fetchval(
        "SELECT count(*) FROM reminders WHERE user_id = $1 AND status = ANY($2::text[])",
        user_id,
        list(OPEN),
    )
    return found or 0


async def reschedule(
    conn: Connection,
    reminder_id: int,
    *,
    text: str,
    first_local: datetime,
    repeat: Repeat,
    next_at: datetime | None,
    status: Status,
) -> None:
    """Set what a reminder says and when; ``status`` is ``active`` while something is
    left to send, else ``finished``. Asking and stopping are cleared."""
    await conn.execute(
        """
        UPDATE reminders
        SET text = $2, first_local = $3, repeat = $4, repeat_every = $5, repeat_days = $6,
            next_at = $7, status = $8, ask_until = NULL, stopped_at = NULL,
            stop_reason = NULL, stop_told_at = NULL, updated_at = now()
        WHERE id = $1
        """,
        reminder_id,
        text,
        first_local,
        repeat.kind,
        repeat.every,
        _days(repeat),
        next_at,
        status,
    )


async def set_next(
    conn: Connection, reminder_id: int, next_at: datetime | None, *, status: Status
) -> None:
    """After an occurrence: the next one, or none (``finished``)."""
    await conn.execute(
        "UPDATE reminders SET next_at = $2, status = $3, updated_at = now() WHERE id = $1",
        reminder_id,
        next_at,
        status,
    )


async def start_asking(conn: Connection, reminder_id: int, until: datetime) -> None:
    """Waiting for Yes or No: nothing more is sent until then."""
    await conn.execute(
        """
        UPDATE reminders SET status = 'asking', ask_until = $2, next_at = NULL, updated_at = now()
        WHERE id = $1
        """,
        reminder_id,
        until,
    )


async def stop(conn: Connection, reminder_id: int, reason: StopReason) -> bool:
    """Stop an open reminder (No, or no answer); False if it was not open."""
    result = await conn.execute(
        """
        UPDATE reminders
        SET status = 'stopped', stop_reason = $2, stopped_at = now(), ask_until = NULL,
            next_at = NULL, updated_at = now()
        WHERE id = $1 AND status IN ('active', 'asking')
        """,
        reminder_id,
        reason,
    )
    return result == "UPDATE 1"


async def cancel(conn: Connection, user_id: int, reminder_ids: Sequence[int]) -> list[Reminder]:
    """Cancel those of the user's reminders that are not closed yet; returns them."""
    rows = await conn.fetch(
        f"""
        UPDATE reminders
        SET status = 'cancelled', next_at = NULL, ask_until = NULL, stopped_at = NULL,
            stop_reason = NULL, updated_at = now()
        WHERE user_id = $1 AND id = ANY($2::bigint[])
          AND status IN ('active', 'asking', 'stopped')
        RETURNING {_COLUMNS}
        """,
        user_id,
        list(reminder_ids),
    )
    return [_reminder(row) for row in rows]


async def untold_stopped(conn: Connection, user_id: int) -> list[Reminder]:
    rows = await conn.fetch(
        f"""
        SELECT {_COLUMNS} FROM reminders
        WHERE user_id = $1 AND status = 'stopped' AND stop_told_at IS NULL
        ORDER BY stopped_at, id
        """,
        user_id,
    )
    return [_reminder(row) for row in rows]


async def mark_stop_told(conn: Connection, reminder_ids: Sequence[int]) -> None:
    await conn.execute(
        "UPDATE reminders SET stop_told_at = now() WHERE id = ANY($1::bigint[])",
        list(reminder_ids),
    )


async def delete_closed(conn: Connection, *, stopped_days: int, closed_days: int) -> int:
    """Delete stopped reminders after ``stopped_days`` and finished or cancelled ones
    after ``closed_days`` (their occurrences go with them)."""
    result = await conn.execute(
        """
        DELETE FROM reminders
        WHERE (status = 'stopped' AND stopped_at < now() - make_interval(days => $1))
           OR (status IN ('finished', 'cancelled')
               AND updated_at < now() - make_interval(days => $2))
        """,
        stopped_days,
        closed_days,
    )
    return int(result.split()[-1])


# --- occurrences ---------------------------------------------------------------------


async def add_occurrence(
    conn: Connection,
    *,
    reminder_id: int,
    user_id: int,
    due_at: datetime,
    outcome: Outcome,
    snoozed: bool = False,
) -> Occurrence | None:
    """Record that an occurrence fired; None if it had fired already."""
    row = await conn.fetchrow(
        f"""
        INSERT INTO reminder_occurrences (reminder_id, user_id, due_at, outcome, snoozed)
        VALUES ($1, $2, $3, $4, $5)
        ON CONFLICT (reminder_id, due_at) DO NOTHING
        RETURNING {_OCCURRENCE_COLUMNS}
        """,
        reminder_id,
        user_id,
        due_at,
        outcome,
        snoozed,
    )
    return _occurrence(row) if row else None


async def get_occurrence(
    conn: Connection, occurrence_id: int, *, user_id: int | None = None
) -> Occurrence | None:
    row = await conn.fetchrow(
        f"""
        SELECT {_OCCURRENCE_COLUMNS} FROM reminder_occurrences
        WHERE id = $1 AND ($2::bigint IS NULL OR user_id = $2)
        """,
        occurrence_id,
        user_id,
    )
    return _occurrence(row) if row else None


async def mark_done(conn: Connection, occurrence_id: int) -> bool:
    """The user pressed Done; False if it was done before."""
    result = await conn.execute(
        "UPDATE reminder_occurrences SET done_at = now() WHERE id = $1 AND done_at IS NULL",
        occurrence_id,
    )
    return result == "UPDATE 1"


async def latest_occurrence(conn: Connection, reminder_id: int) -> Occurrence | None:
    row = await conn.fetchrow(
        f"""
        SELECT {_OCCURRENCE_COLUMNS} FROM reminder_occurrences
        WHERE reminder_id = $1 ORDER BY due_at DESC LIMIT 1
        """,
        reminder_id,
    )
    return _occurrence(row) if row else None


async def untold_missed(conn: Connection, user_id: int) -> list[tuple[Occurrence, str]]:
    """Missed occurrences the user was not told about yet, with the reminder's text."""
    rows = await conn.fetch(
        f"""
        SELECT {", ".join("o." + c for c in _OCCURRENCE_COLUMNS.split(", "))}, r.text
        FROM reminder_occurrences o JOIN reminders r ON r.id = o.reminder_id
        WHERE o.user_id = $1 AND o.outcome = 'missed' AND o.told_at IS NULL
        ORDER BY o.due_at
        """,
        user_id,
    )
    return [(_occurrence(row), row["text"]) for row in rows]


async def mark_told(conn: Connection, occurrence_ids: Sequence[int]) -> None:
    await conn.execute(
        "UPDATE reminder_occurrences SET told_at = now() WHERE id = ANY($1::bigint[])",
        list(occurrence_ids),
    )
