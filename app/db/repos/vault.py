"""The ``user_keys``, ``vault_items`` and ``vault_reads`` tables.

Plain storage of sealed bytes: nothing here can decrypt. ``app/vault/service.py`` is the
only reader of values.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from app.db.pool import Connection

Kind = Literal["google_token", "site_login", "otp"]
Status = Literal["pending", "active"]

_COLUMNS = "id, user_id, kind, label, sealed, status, expires_at, created_at"


@dataclass(frozen=True)
class Item:
    id: UUID
    user_id: int
    kind: Kind
    label: str
    sealed: bytes
    status: Status
    expires_at: datetime | None
    created_at: datetime

    def __repr__(self) -> str:  # the sealed bytes stay out of logs and tracebacks
        return f"Item(id={self.id}, user_id={self.user_id}, kind={self.kind}, status={self.status})"


def _item(row) -> Item:
    return Item(
        id=row["id"],
        user_id=row["user_id"],
        kind=row["kind"],
        label=row["label"],
        sealed=bytes(row["sealed"]),
        status=row["status"],
        expires_at=row["expires_at"],
        created_at=row["created_at"],
    )


# --- user keys ---


async def user_key(conn: Connection, user_id: int) -> tuple[bytes, bytes] | None:
    """The user's wrapped data key and the ID of the master key that wraps it."""
    row = await conn.fetchrow(
        "SELECT wrapped, master_id FROM user_keys WHERE user_id = $1", user_id
    )
    return None if row is None else (bytes(row["wrapped"]), bytes(row["master_id"]))


async def add_user_key(conn: Connection, user_id: int, wrapped: bytes, master_id: bytes) -> bool:
    """Store a new wrapped key; False if the user already had one (a race lost)."""
    status = await conn.execute(
        "INSERT INTO user_keys (user_id, wrapped, master_id) VALUES ($1, $2, $3) "
        "ON CONFLICT (user_id) DO NOTHING",
        user_id,
        wrapped,
        master_id,
    )
    return status.endswith(" 1")


async def keys_wrapped_by(conn: Connection, master_id: bytes) -> list[tuple[int, bytes]]:
    """Every (user, wrapped key) under one master key, locked for a rotation."""
    rows = await conn.fetch(
        "SELECT user_id, wrapped FROM user_keys WHERE master_id = $1 FOR UPDATE", master_id
    )
    return [(row["user_id"], bytes(row["wrapped"])) for row in rows]


async def rewrap(conn: Connection, user_id: int, wrapped: bytes, master_id: bytes) -> None:
    await conn.execute(
        "UPDATE user_keys SET wrapped = $2, master_id = $3, updated_at = now() WHERE user_id = $1",
        user_id,
        wrapped,
        master_id,
    )


async def master_ids(conn: Connection) -> dict[bytes, int]:
    """How many user keys each master key wraps."""
    rows = await conn.fetch("SELECT master_id, count(*) AS n FROM user_keys GROUP BY master_id")
    return {bytes(row["master_id"]): row["n"] for row in rows}


# --- items ---


async def add_item(
    conn: Connection,
    *,
    item_id: UUID,
    user_id: int,
    kind: Kind,
    label: str,
    sealed: bytes,
    status: Status,
    expires_at: datetime | None,
) -> Item:
    row = await conn.fetchrow(
        f"""
        INSERT INTO vault_items (id, user_id, kind, label, sealed, status, expires_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        RETURNING {_COLUMNS}
        """,
        item_id,
        user_id,
        kind,
        label,
        sealed,
        status,
        expires_at,
    )
    return _item(row)


async def get_item(conn: Connection, user_id: int, item_id: UUID) -> Item | None:
    """One of this user's items; another user's ID finds nothing."""
    row = await conn.fetchrow(
        f"SELECT {_COLUMNS} FROM vault_items WHERE id = $1 AND user_id = $2", item_id, user_id
    )
    return None if row is None else _item(row)


async def items(
    conn: Connection, user_id: int, kind: Kind, *, status: Status | None = None
) -> list[Item]:
    rows = await conn.fetch(
        f"""
        SELECT {_COLUMNS} FROM vault_items
        WHERE user_id = $1 AND kind = $2 AND ($3::text IS NULL OR status = $3)
        ORDER BY created_at
        """,
        user_id,
        kind,
        status,
    )
    return [_item(row) for row in rows]


async def replace_sealed(conn: Connection, user_id: int, item_id: UUID, sealed: bytes) -> bool:
    status = await conn.execute(
        "UPDATE vault_items SET sealed = $3, updated_at = now() WHERE id = $1 AND user_id = $2",
        item_id,
        user_id,
        sealed,
    )
    return status.endswith(" 1")


async def activate(conn: Connection, user_id: int, item_id: UUID) -> bool:
    status = await conn.execute(
        """
        UPDATE vault_items SET status = 'active', expires_at = NULL, updated_at = now()
        WHERE id = $1 AND user_id = $2 AND status = 'pending'
        """,
        item_id,
        user_id,
    )
    return status.endswith(" 1")


async def delete_item(conn: Connection, user_id: int, item_id: UUID) -> bool:
    status = await conn.execute(
        "DELETE FROM vault_items WHERE id = $1 AND user_id = $2", item_id, user_id
    )
    return status.endswith(" 1")


async def delete_expired(conn: Connection) -> int:
    """Pending items never confirmed, and codes past their time."""
    status = await conn.execute(
        "DELETE FROM vault_items WHERE expires_at IS NOT NULL AND expires_at < now()"
    )
    return int(status.split()[-1])


# --- reads ---


async def log_read(
    conn: Connection, *, item_id: UUID, user_id: int, tool: str, run_id: int | None
) -> None:
    await conn.execute(
        "INSERT INTO vault_reads (item_id, user_id, tool, run_id) VALUES ($1, $2, $3, $4)",
        item_id,
        user_id,
        tool,
        run_id,
    )


async def delete_old_reads(conn: Connection, days: int) -> int:
    status = await conn.execute(
        "DELETE FROM vault_reads WHERE read_at < now() - make_interval(days => $1)", days
    )
    return int(status.split()[-1])
