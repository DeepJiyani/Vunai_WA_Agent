"""The vault's part of a turn (Phase 7), done by code before the model.

- ``vault_confirm``: a page stored a new Google sign-in or login; ask "Is this you?"
  with Yes and No.
- ``cfm:<item>:yes|no``: Yes makes it active (a new Google sign-in replaces the old
  one, which is withdrawn at Google); No removes it.
- ``vault_expire``: no answer in time; a still-pending item is removed.
"""

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING
from uuid import UUID

from app.core.logging import get_logger
from app.db.pool import Connection
from app.db.repos import accounts, conversations, events, messages, outbound
from app.db.repos import vault as vault_repo
from app.db.repos.conversations import Claim
from app.db.repos.events import Event
from app.db.repos.messages import Inbound
from app.db.repos.users import User
from app.messaging.content import Button, Content
from app.messaging.fallbacks import language_for
from app.messaging.outbound import Outbox
from app.vault.confirm import CONFIRM_EVENT, EXPIRE_EVENT
from app.vault.google_oauth import SCOPES, Tokens
from app.vault.texts import text
from app.worker.routing import button_id

if TYPE_CHECKING:
    from app.worker.turn import TurnDeps

logger = get_logger("worker.vault")

_CONFIRM = re.compile(r"^cfm:([0-9a-f-]{36}):(yes|no)$")


def _item_id(event: Event) -> UUID | None:
    try:
        return UUID(str((event.payload or {}).get("item_id")))
    except ValueError:
        return None


async def handle(
    deps: "TurnDeps",
    claim: Claim,
    user: User,
    outbox: Outbox,
    batch: Sequence[Event],
    inbound: Sequence[Inbound],
) -> set[int]:
    """Handle the vault's events and presses in ``batch``; returns their event IDs.

    Raises:
        LockLost: another worker took over.
    """
    handled: set[int] = set()
    by_message = {m.id: m for m in inbound}
    language = language_for(user.language, "")
    for event in batch:
        if event.kind in (CONFIRM_EVENT, EXPIRE_EVENT):
            draft, withdrawn = await _event(deps, claim, user, event, language)
        else:
            message = by_message.get(event.message_id) if event.message_id else None
            found = button_id(message) if message else None
            match = _CONFIRM.match(found) if found else None
            if match is None or message is None:
                continue
            draft, withdrawn = await _press(
                deps, claim, user, event, message, UUID(match.group(1)), match.group(2) == "yes"
            )
        handled.add(event.id)
        if deps.google is not None:
            for tokens in withdrawn:  # after commit: the sign-in is already gone here
                await deps.google.revoke(tokens)
        if draft is not None:
            await outbox.send(draft)
    return handled


async def _event(
    deps: "TurnDeps", claim: Claim, user: User, event: Event, language: str
) -> tuple[int | None, list[Tokens]]:
    item_id = _item_id(event)
    async with conversations.fenced(deps.pool, claim) as (conn, _):
        await events.mark_processed(conn, user.id, [event.id])
        item = await vault_repo.get_item(conn, user.id, item_id) if item_id else None
        if item is None or item.status != "pending":
            return None, []
        if event.kind == EXPIRE_EVENT:
            logger.info("A %s of user %s was not confirmed in time", item.kind, user.id)
            return None, await _remove(deps, conn, user.id, item)
        if item.kind == "google_token":
            question = text("confirm_google", language, account=item.label)
        else:
            site, _, username = item.label.partition(", ")
            question = text("confirm_login", language, site=site, username=username)
        buttons = (
            Button(f"cfm:{item.id}:yes", text("button_yes", language)),
            Button(f"cfm:{item.id}:no", text("button_no", language)),
        )
        draft = await outbound.create_draft(
            conn, user_id=user.id, kind="notice", body=question, content=Content(buttons=buttons)
        )
        return draft, []


async def _press(
    deps: "TurnDeps",
    claim: Claim,
    user: User,
    event: Event,
    message: Inbound,
    item_id: UUID,
    yes: bool,
) -> tuple[int | None, list[Tokens]]:
    language = language_for(user.language, "")
    async with conversations.fenced(deps.pool, claim) as (conn, _):
        await messages.mark_as_commands(conn, [message.id])
        await events.mark_processed(conn, user.id, [event.id])
        item = await vault_repo.get_item(conn, user.id, item_id)
        withdrawn: list[Tokens] = []
        if item is None or item.status != "pending":
            answer = text("confirm_expired", language)
        elif not yes:
            withdrawn = await _remove(deps, conn, user.id, item)
            answer = text("rejected", language)
        elif item.kind == "google_token":
            old = await accounts.connect_google(
                conn, user_id=user.id, label=item.label, scopes=list(SCOPES), item_id=item.id
            )
            await vault_repo.activate(conn, user.id, item.id)
            if old is not None and deps.google is not None:
                tokens = await deps.google.withdraw(conn, user.id, old, tool="confirm")
                withdrawn = [tokens] if tokens else []
            answer = text("confirmed_google", language, account=item.label)
            logger.info("User %s connected a Google account", user.id)
        else:
            await vault_repo.activate(conn, user.id, item.id)
            answer = text("confirmed_login", language, site=item.label.partition(", ")[0])
            logger.info("User %s saved a login", user.id)
        draft = await outbound.create_draft(conn, user_id=user.id, kind="notice", body=answer)
        return draft, withdrawn


async def _remove(
    deps: "TurnDeps", conn: Connection, user_id: int, item: vault_repo.Item
) -> list[Tokens]:
    if item.kind == "google_token" and deps.google is not None:
        tokens = await deps.google.withdraw(conn, user_id, item.id, tool="confirm")
        return [tokens] if tokens else []
    await vault_repo.delete_item(conn, user_id, item.id)
    return []
