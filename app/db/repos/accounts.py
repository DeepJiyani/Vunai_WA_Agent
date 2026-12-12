"""The ``connected_accounts`` table: a user's Google account, at most one live.

A new sign-in waits in the vault as a pending item until the user confirms it in
WhatsApp; only then is it written here, replacing the one before.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from app.db.pool import Connection

Status = Literal["pending", "active", "expired", "revoked"]

_COLUMNS = "id, user_id, provider, account_label, scopes, status, vault_item_id, connected_at"


@dataclass(frozen=True)
class Account:
    id: int
    user_id: int
    provider: str
    account_label: str
    scopes: list[str]
    status: Status
    vault_item_id: UUID | None
    connected_at: datetime | None


async def google(conn: Connection, user_id: int, *, lock: bool = False) -> Account | None:
    """The user's live Google account (active or expired), if any."""
    row = await conn.fetchrow(
        f"""
        SELECT {_COLUMNS} FROM connected_accounts
        WHERE user_id = $1 AND provider = 'google' AND status IN ('active', 'expired')
        {"FOR UPDATE" if lock else ""}
        """,
        user_id,
    )
    return None if row is None else Account(**dict(row))


async def connect_google(
    conn: Connection, *, user_id: int, label: str, scopes: list[str], item_id: UUID
) -> UUID | None:
    """Make this sign-in the user's Google account. Returns the vault item of the one it
    replaces (the caller revokes and deletes it), or None."""
    old = await google(conn, user_id, lock=True)
    if old is None:
        await conn.execute(
            """
            INSERT INTO connected_accounts
                (user_id, provider, account_label, scopes, status, vault_item_id, connected_at)
            VALUES ($1, 'google', $2, $3, 'active', $4, now())
            """,
            user_id,
            label,
            scopes,
            item_id,
        )
        return None
    await conn.execute(
        """
        UPDATE connected_accounts
        SET account_label = $2, scopes = $3, status = 'active', vault_item_id = $4,
            connected_at = now(), updated_at = now()
        WHERE id = $1
        """,
        old.id,
        label,
        scopes,
        item_id,
    )
    return old.vault_item_id


async def set_status(conn: Connection, account_id: int, status: Status) -> None:
    await conn.execute(
        "UPDATE connected_accounts SET status = $2, updated_at = now() WHERE id = $1",
        account_id,
        status,
    )
