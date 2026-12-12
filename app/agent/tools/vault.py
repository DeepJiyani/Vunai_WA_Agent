"""The vault tools (Phase 7): links to connect Google or save a login; list and delete
logins; disconnect Google.

A link is never shown to the model: the tool makes it and drafts it as a message of its
own, sent by code after the reply. A link is never made after web or email content in
the same run (a poisoned page must not get the bot to hand one out), and at most
``LINKS_PER_DAY`` a day.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field

from app.agent.registry import NoArgs, Tool, ToolContext, ToolOutput, ToolRefused
from app.db.pool import Connection
from app.db.repos import accounts, outbound
from app.db.repos import vault as vault_repo
from app.db.repos.links import Purpose
from app.messaging.fallbacks import language_for
from app.vault import links
from app.vault.google import GoogleAccess
from app.vault.links import TooManyLinks
from app.vault.texts import text

SENT = (
    "The link went to the user in a message of its own, after your reply. Tell them to "
    "open it; never write an address yourself."
)


@dataclass(frozen=True)
class VaultAccess:
    base_url: str
    link_minutes: int
    links_per_day: int
    google: GoogleAccess | None = None


async def _language(conn: Connection, ctx: ToolContext) -> str:
    stored = await conn.fetchval("SELECT language FROM users WHERE id = $1", ctx.user_id)
    return language_for(stored, ctx.user_text)


async def _send_link(
    conn: Connection, ctx: ToolContext, access: VaultAccess, purpose: Purpose
) -> int:
    language = await _language(conn, ctx)
    try:
        made = await links.make(
            conn, user_id=ctx.user_id, purpose=purpose, language=language,
            base_url=access.base_url, minutes=access.link_minutes,
            per_day=access.links_per_day,
        )  # fmt: skip
    except TooManyLinks as exc:
        raise ToolRefused(
            "too_many_links", "No more links today. Tell the user to try again tomorrow."
        ) from exc
    key = "link_google" if purpose == "google" else "link_login"
    body = text(key, language, minutes=str(made.minutes), url=made.url)
    await outbound.create_draft(conn, user_id=ctx.user_id, kind="notice", body=body)
    return made.minutes


class ConnectGoogle(Tool[NoArgs]):
    name = "connect_google"
    description = (
        "Send the user a one-time link to connect (or reconnect) their Google account, "
        "for Calendar and Gmail. The link goes in a message of its own."
    )
    args = NoArgs
    risk = "WRITE"
    transactional = True
    never_after_outside = True

    def __init__(self, access: VaultAccess) -> None:
        self.access = access

    async def apply(self, conn: Connection, ctx: ToolContext, args: NoArgs) -> ToolOutput:
        minutes = await _send_link(conn, ctx, self.access, "google")
        return ToolOutput(
            {"link": SENT, "valid_minutes": minutes},
            digest_line="Sent a link to connect Google.",
            checkable=(str(minutes),),
        )


class LoginArgs(BaseModel):
    site: str | None = Field(default=None, max_length=100, description="The site, if named.")


class AddLogin(Tool[LoginArgs]):
    name = "add_login"
    description = (
        "Send the user a one-time link to a page where they save a website login. Use it "
        "whenever they want to give a password: passwords are never typed in this chat."
    )
    args = LoginArgs
    risk = "WRITE"
    transactional = True
    never_after_outside = True

    def __init__(self, access: VaultAccess) -> None:
        self.access = access

    async def apply(self, conn: Connection, ctx: ToolContext, args: LoginArgs) -> ToolOutput:
        minutes = await _send_link(conn, ctx, self.access, "login")
        return ToolOutput(
            {"link": SENT, "valid_minutes": minutes},
            digest_line="Sent a link to save a login.",
            checkable=(str(minutes),),
        )


class ListLogins(Tool[NoArgs]):
    name = "list_logins"
    description = "The website logins the user saved: site and a masked username only."
    args = NoArgs
    risk = "READ"

    async def run(self, ctx: ToolContext, args: NoArgs) -> ToolOutput:
        async with ctx.pool.acquire() as conn:
            found = await vault_repo.items(conn, ctx.user_id, "site_login", status="active")
            account = await accounts.google(conn, ctx.user_id)
        payload: dict[str, Any] = {
            "logins": [{"login": str(i.id), "label": i.label} for i in found],
            "google": account.status if account else "not connected",
        }
        if account is not None and account.status == "active":
            payload["google_account"] = account.account_label
        return ToolOutput(payload, digest_line=f"Listed {len(found)} saved login(s).")


class DeleteLoginArgs(BaseModel):
    login: str = Field(description="The login's ID from list_logins.")


class DeleteLogin(Tool[DeleteLoginArgs]):
    name = "delete_login"
    description = "Delete one saved website login."
    args = DeleteLoginArgs
    risk = "WRITE"
    transactional = True

    def redact(self, args: DeleteLoginArgs) -> dict[str, Any]:
        return {"login": args.login}

    def summary(self, args: DeleteLoginArgs, timezone: str) -> str:
        return f"Delete a saved login ({args.login[:8]})"

    async def apply(self, conn: Connection, ctx: ToolContext, args: DeleteLoginArgs) -> ToolOutput:
        try:
            item_id = UUID(args.login)
        except ValueError as exc:
            raise ToolRefused("no_such_login", "There is no such login. List them again.") from exc
        item = await vault_repo.get_item(conn, ctx.user_id, item_id)
        if item is None or item.kind != "site_login":
            raise ToolRefused("no_such_login", "There is no such login. List them again.")
        await vault_repo.delete_item(conn, ctx.user_id, item.id)
        return ToolOutput({"deleted": item.label}, digest_line=f"Deleted the login {item.label}.")


class DisconnectGoogle(Tool[NoArgs]):
    name = "disconnect_google"
    description = (
        "Disconnect the user's Google account: access is withdrawn at Google and the "
        "sign-in deleted here. Calendar and Gmail stop working until they connect again."
    )
    args = NoArgs
    risk = "WRITE"
    timeout_s = 20.0

    def __init__(self, access: VaultAccess) -> None:
        self.access = access

    def summary(self, args: NoArgs, timezone: str) -> str:
        return "Disconnect your Google account"

    async def run(self, ctx: ToolContext, args: NoArgs) -> ToolOutput:
        google = self.access.google
        if google is None:
            raise ToolRefused("google_not_connected", "Google is not connected.")
        async with ctx.pool.acquire() as conn, conn.transaction():
            account = await accounts.google(conn, ctx.user_id, lock=True)
            if account is None:
                raise ToolRefused("google_not_connected", "Google is not connected.")
            tokens = None
            if account.vault_item_id is not None:
                tokens = await google.withdraw(
                    conn, ctx.user_id, account.vault_item_id, tool=self.name
                )
            await accounts.set_status(conn, account.id, "revoked")
        await google.revoke(tokens)  # after the commit; best effort, logged by the client
        return ToolOutput({"disconnected": True}, digest_line="Disconnected Google.")

    async def find_by_key(self, ctx: ToolContext, key: UUID) -> ToolOutput | None:
        async with ctx.pool.acquire() as conn:
            account = await accounts.google(conn, ctx.user_id)
        return ToolOutput({"disconnected": True}) if account is None else None


def vault_tools(access: VaultAccess) -> list[Tool[Any]]:
    tools: list[Tool[Any]] = [ConnectGoogle(access), AddLogin(access), ListLogins()]
    tools += [DeleteLogin(), DisconnectGoogle(access)]
    return tools
