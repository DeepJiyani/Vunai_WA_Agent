"""The ``approvals`` table: actions frozen until the user approves them.

An approval is written in the transaction that saves the reply of the run that
proposed it; it moves ``waiting -> running -> done | failed`` on Approve (``running``
is committed before an action with an outside effect runs), or to ``cancelled`` or
``expired``. Its arguments and their hash never change.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

import asyncpg

from app.db.pool import Connection

Status = Literal["waiting", "running", "done", "cancelled", "expired", "failed"]

_COLUMNS = (
    "id, user_id, task_id, run_id, tool, args, args_hash, summary, key, status, result, "
    "outbound_id, delivered_at, decided_at, created_at"
)


@dataclass(frozen=True)
class Approval:
    id: int
    user_id: int
    task_id: int | None
    run_id: int | None
    tool: str
    args: dict[str, Any]
    args_hash: bytes
    summary: str
    key: UUID
    status: Status
    result: dict[str, Any] | None
    outbound_id: int | None
    delivered_at: datetime | None
    decided_at: datetime | None
    created_at: datetime


def _approval(row: asyncpg.Record) -> Approval:
    return Approval(**dict(row))


async def add(
    conn: Connection,
    *,
    user_id: int,
    task_id: int | None,
    run_id: int | None,
    tool: str,
    args: dict[str, Any],
    args_hash: bytes,
    summary: str,
    key: UUID,
) -> Approval:
    row = await conn.fetchrow(
        f"""
        INSERT INTO approvals (user_id, task_id, run_id, tool, args, args_hash, summary, key)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        RETURNING {_COLUMNS}
        """,
        user_id,
        task_id,
        run_id,
        tool,
        args,
        args_hash,
        summary,
        key,
    )
    assert row is not None
    return _approval(row)


async def get(
    conn: Connection, approval_id: int, *, user_id: int | None = None, lock: bool = False
) -> Approval | None:
    row = await conn.fetchrow(
        f"""
        SELECT {_COLUMNS} FROM approvals
        WHERE id = $1 AND ($2::bigint IS NULL OR user_id = $2)
        {"FOR UPDATE" if lock else ""}
        """,
        approval_id,
        user_id,
    )
    return _approval(row) if row else None


async def set_outbound(conn: Connection, approval_id: int, outbound_id: int) -> None:
    await conn.execute(
        "UPDATE approvals SET outbound_id = $2 WHERE id = $1", approval_id, outbound_id
    )


async def waiting_for_user(conn: Connection, user_id: int) -> list[Approval]:
    rows = await conn.fetch(
        f"SELECT {_COLUMNS} FROM approvals WHERE user_id = $1 AND status = 'waiting' ORDER BY id",
        user_id,
    )
    return [_approval(r) for r in rows]


async def running_for_user(conn: Connection, user_id: int) -> list[Approval]:
    rows = await conn.fetch(
        f"SELECT {_COLUMNS} FROM approvals WHERE user_id = $1 AND status = 'running' ORDER BY id",
        user_id,
    )
    return [_approval(r) for r in rows]


async def decide(
    conn: Connection,
    approval_id: int,
    status: Status,
    *,
    result: dict[str, Any] | None = None,
) -> None:
    await conn.execute(
        """
        UPDATE approvals SET status = $2, result = COALESCE($3, result),
            decided_at = COALESCE(decided_at, now())
        WHERE id = $1
        """,
        approval_id,
        status,
        result,
    )


async def close_for_task(conn: Connection, task_id: int) -> int:
    """Cancel the waiting approvals of a task."""
    result = await conn.execute(
        "UPDATE approvals SET status = 'cancelled', decided_at = now() "
        "WHERE task_id = $1 AND status = 'waiting'",
        task_id,
    )
    return int(result.split()[-1])


async def mark_delivered(conn: Connection, outbound_id: int) -> None:
    """Meta delivered the approval's message: its 15 minutes start now."""
    await conn.execute(
        "UPDATE approvals SET delivered_at = now() WHERE outbound_id = $1 AND delivered_at IS NULL",
        outbound_id,
    )


async def sent_at(conn: Connection, approval: Approval) -> datetime | None:
    """When the approval's message went out (None: not yet)."""
    if approval.outbound_id is None:
        return None
    return await conn.fetchval(
        "SELECT sending_at FROM outbound_messages WHERE id = $1 AND status <> 'draft'",
        approval.outbound_id,
    )


async def last_outbound_id(conn: Connection, user_id: int) -> int | None:
    """The last message sent to the user (for "a typed yes counts only if the approval
    was the bot's last message")."""
    return await conn.fetchval(
        """
        SELECT id FROM outbound_messages
        WHERE user_id = $1 AND status IN ('sending', 'sent', 'delivered', 'read')
        ORDER BY id DESC LIMIT 1
        """,
        user_id,
    )
