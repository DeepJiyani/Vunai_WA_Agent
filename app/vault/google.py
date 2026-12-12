"""A user's Google sign-in, for tool code (Phase 7).

``access_token`` gives a fresh access token: it reads the sealed tokens (logged as a
vault read), refreshes them near their end, and seals the new ones. ``invalid_grant``
marks the account expired: Google ends a test app's sign-in after 7 days.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import UUID

import asyncpg
import httpx

from app.core.config import Settings
from app.core.logging import get_logger
from app.db.pool import Connection
from app.db.repos import accounts
from app.db.repos import vault as vault_repo
from app.vault import google_oauth
from app.vault.google_oauth import GoogleDisconnected, Tokens
from app.vault.service import Vault

logger = get_logger("vault.google")


class NotConnected(Exception):
    """The user has no working Google sign-in (none, expired or withdrawn)."""

    def __init__(self, expired: bool = False) -> None:
        super().__init__("expired" if expired else "not connected")
        self.expired = expired


@dataclass(frozen=True)
class GoogleAccess:
    http: httpx.AsyncClient
    settings: Settings
    vault: Vault

    async def tokens(
        self, conn: Connection, user_id: int, item_id: UUID, *, tool: str, run_id: int | None
    ) -> Tokens:
        return Tokens.from_json(
            await self.vault.read_json(
                conn, user_id=user_id, item_id=item_id, tool=tool, run_id=run_id
            )
        )

    async def access_token(
        self,
        conn: Connection,
        user_id: int,
        *,
        tool: str,
        run_id: int | None = None,
        force: bool = False,
    ) -> str:
        """A working access token for the user's Google account.

        Raises:
            NotConnected: no account, or it has expired (``expired`` says which).
        """
        account = await accounts.google(conn, user_id)
        if account is None or account.vault_item_id is None:
            raise NotConnected()
        if account.status == "expired":
            raise NotConnected(expired=True)
        tokens = await self.tokens(conn, user_id, account.vault_item_id, tool=tool, run_id=run_id)
        if tokens.fresh() and not force:
            return tokens.access_token
        try:
            tokens = await google_oauth.refresh(self.http, self.settings, tokens)
        except GoogleDisconnected:
            await accounts.set_status(conn, account.id, "expired")
            logger.info("The Google sign-in of user %s has expired", user_id)
            raise NotConnected(expired=True) from None
        await self.vault.replace(
            conn,
            user_id=user_id,
            item_id=account.vault_item_id,
            value=json.dumps(tokens.to_json()).encode(),
        )
        return tokens.access_token

    async def withdraw(
        self, conn: Connection, user_id: int, item_id: UUID, *, tool: str
    ) -> Tokens | None:
        """Read and delete a sign-in's tokens; the caller revokes them at Google after commit."""
        try:
            tokens = await self.tokens(conn, user_id, item_id, tool=tool, run_id=None)
        except Exception:  # noqa: BLE001 - unreadable: delete it all the same
            tokens = None
        await vault_repo.delete_item(conn, user_id, item_id)
        return tokens

    async def revoke(self, tokens: Tokens | None) -> None:
        if tokens is not None:
            await google_oauth.revoke(self.http, self.settings, tokens)

    def token_source(
        self, pool: asyncpg.Pool, user_id: int, *, tool: str, run_id: int | None = None
    ) -> Callable[[bool], Awaitable[str]]:
        """What an API client calls for a token; ``force`` asks for a refreshed one. An
        expiry found here is committed before NotConnected goes up."""

        async def get(force: bool) -> str:
            failed: NotConnected | None = None
            async with pool.acquire() as conn, conn.transaction():
                try:
                    return await self.access_token(
                        conn, user_id, tool=tool, run_id=run_id, force=force
                    )
                except NotConnected as exc:
                    failed = exc
            raise failed

        return get
