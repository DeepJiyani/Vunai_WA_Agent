"""The ``undo_actions`` table: Calendar changes that can be undone with a button."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from app.db.pool import Connection

Kind = Literal["calendar_create", "calendar_update"]

_COLUMNS = "id, user_id, call_key, kind, label, data, offered, created_at, expires_at, done_at"


@dataclass(frozen=True)
class Undo:
    id: int
    user_id: int
    call_key: UUID
    kind: Kind
    label: str
    data: dict[str, Any]
    offered: bool
    created_at: datetime
    expires_at: datetime
    done_at: datetime | None


async def add(
    conn: Connection,
    *,
    user_id: int,
    call_key: UUID,
    kind: Kind,
    label: str,
    data: dict[str, Any],
    minutes: int,
) -> None:
    """Once per call: a call repeated after a restart adds nothing."""
    await conn.execute(
        """
        INSERT INTO undo_actions (user_id, call_key, kind, label, data, expires_at)
        VALUES ($1, $2, $3, $4, $5, now() + make_interval(mins => $6))
        ON CONFLICT (call_key) DO NOTHING
        """,
        user_id,
        call_key,
        kind,
        label[:300],
        data,
        minutes,
    )


async def take_unoffered(conn: Connection, user_id: int) -> list[Undo]:
    """The undos not yet offered with a button; they count as offered from now."""
    rows = await conn.fetch(
        f"""
        UPDATE undo_actions SET offered = true
        WHERE user_id = $1 AND NOT offered AND done_at IS NULL
        RETURNING {_COLUMNS}
        """,
        user_id,
    )
    return sorted((Undo(**dict(r)) for r in rows), key=lambda u: u.id)


async def get(conn: Connection, user_id: int, undo_id: int, *, lock: bool = False) -> Undo | None:
    row = await conn.fetchrow(
        f"SELECT {_COLUMNS} FROM undo_actions WHERE id = $1 AND user_id = $2"
        + (" FOR UPDATE" if lock else ""),
        undo_id,
        user_id,
    )
    return None if row is None else Undo(**dict(row))


async def mark_done(conn: Connection, undo_id: int) -> None:
    await conn.execute("UPDATE undo_actions SET done_at = now() WHERE id = $1", undo_id)


async def delete_old(conn: Connection) -> int:
    status = await conn.execute(
        "DELETE FROM undo_actions WHERE expires_at < now() - interval '1 day'"
    )
    return int(status.split()[-1])
