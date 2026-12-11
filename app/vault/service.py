"""The vault service: the only code that turns a sealed item back into its value.

Values go to tool code only. Every read is logged (``vault_reads``) without the value.
A value is never put into a tool's output, a journal row, a log line or a prompt.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from app.core.config import Settings
from app.db.pool import Connection
from app.db.repos import vault as repo
from app.vault.crypto import (
    MasterKey,
    VaultError,
    new_data_key,
    open_item,
    rewrap_user_key,
    seal_item,
    unwrap_user_key,
    wrap_user_key,
)


class VaultUnavailable(Exception):
    """No master key is set, or the one set does not open this user's key."""


@dataclass(frozen=True)
class Vault:
    master: MasterKey
    old: MasterKey | None = None

    @classmethod
    def from_settings(cls, settings: Settings) -> Vault | None:
        """The vault, or None when no master key is set (nothing can be stored then)."""
        if not settings.VAULT_MASTER_KEY:
            return None
        old = (
            MasterKey.from_text(settings.VAULT_MASTER_KEY_OLD)
            if settings.VAULT_MASTER_KEY_OLD
            else None
        )
        return cls(MasterKey.from_text(settings.VAULT_MASTER_KEY), old)

    def _master_for(self, master_id: bytes) -> MasterKey:
        for key in (self.master, self.old):
            if key is not None and key.id == master_id:
                return key
        raise VaultUnavailable("this user's key is wrapped by a master key that is not set")

    async def _data_key(self, conn: Connection, user_id: int, *, create: bool) -> bytes:
        found = await repo.user_key(conn, user_id)
        if found is None:
            if not create:
                raise VaultError("cannot open")
            await repo.add_user_key(
                conn, user_id, wrap_user_key(self.master, user_id, new_data_key()), self.master.id
            )
            found = await repo.user_key(conn, user_id)
            assert found is not None
        wrapped, master_id = found
        return unwrap_user_key(self._master_for(master_id), user_id, wrapped)

    async def store(
        self,
        conn: Connection,
        *,
        user_id: int,
        kind: repo.Kind,
        label: str,
        value: bytes,
        status: repo.Status = "pending",
        expires_at: datetime | None = None,
    ) -> repo.Item:
        data_key = await self._data_key(conn, user_id, create=True)
        item_id = uuid4()
        return await repo.add_item(
            conn,
            item_id=item_id,
            user_id=user_id,
            kind=kind,
            label=label,
            sealed=seal_item(data_key, user_id, item_id, kind, value),
            status=status,
            expires_at=expires_at,
        )

    async def read(
        self,
        conn: Connection,
        *,
        user_id: int,
        item_id: UUID,
        tool: str,
        run_id: int | None = None,
    ) -> bytes:
        """The value, for tool code. The read is logged in the same transaction."""
        item = await repo.get_item(conn, user_id, item_id)
        if item is None:
            raise VaultError("cannot open")
        data_key = await self._data_key(conn, user_id, create=False)
        value = open_item(data_key, user_id, item.id, item.kind, item.sealed)
        await repo.log_read(conn, item_id=item.id, user_id=user_id, tool=tool, run_id=run_id)
        return value

    async def replace(self, conn: Connection, *, user_id: int, item_id: UUID, value: bytes) -> None:
        """A new value for an item (a refreshed Google token)."""
        item = await repo.get_item(conn, user_id, item_id)
        if item is None:
            raise VaultError("cannot open")
        data_key = await self._data_key(conn, user_id, create=False)
        await repo.replace_sealed(
            conn, user_id, item_id, seal_item(data_key, user_id, item_id, item.kind, value)
        )

    async def store_json(
        self, conn: Connection, *, value: dict[str, Any], **kwargs: Any
    ) -> repo.Item:
        return await self.store(conn, value=json.dumps(value).encode(), **kwargs)

    async def read_json(self, conn: Connection, **kwargs: Any) -> dict[str, Any]:
        return json.loads(await self.read(conn, **kwargs))

    async def rotate(self, conn: Connection) -> int:
        """Re-wrap every user key from the old master key to the current one, in the
        caller's transaction. Items are not touched. Returns how many keys moved."""
        if self.old is None:
            raise VaultUnavailable("VAULT_MASTER_KEY_OLD is not set")
        moved = 0
        for user_id, wrapped in await repo.keys_wrapped_by(conn, self.old.id):
            new = rewrap_user_key(self.old, self.master, user_id, wrapped)
            await repo.rewrap(conn, user_id, new, self.master.id)
            moved += 1
        return moved

    async def unknown_master_ids(self, conn: Connection) -> list[bytes]:
        """Master keys that wrap user keys but are not set: their users' items cannot be read."""
        known = {self.master.id} | ({self.old.id} if self.old else set())
        return [mid for mid in await repo.master_ids(conn) if mid not in known]


async def vault_problems(conn: Connection, vault: Vault | None) -> list[str]:
    """Why the services must not start: secrets exist that the set key cannot open."""
    if vault is None:
        if await repo.master_ids(conn):
            return [
                "VAULT_MASTER_KEY is not set, but the vault holds secrets: put the key back "
                "into .env (from your offline copy)"
            ]
        return []
    if await vault.unknown_master_ids(conn):
        return [
            "VAULT_MASTER_KEY does not match the key that locked the vault: put the right "
            "key back into .env (from your offline copy); python -m scripts.vault_key --status"
        ]
    return []
