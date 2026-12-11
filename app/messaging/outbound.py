"""Sending a message, so that it goes out exactly once whenever that can be known.

    draft -> sending -> sent -> delivered -> read
               |-> draft again (certainly not sent; retried with a growing wait)
               |-> held (24-hour window closed and no template; released when the user writes)
               |-> failed (Meta refused it, or the retries ran out)
               '-> stays sending when in doubt, until ``check_after``

A draft only moves to sending inside a fenced transaction, so a worker that lost the
user's lock can never send. The outcome of the call to Meta is recorded without the
fence, keyed to the attempt, because the message may be out whatever happened to the
lock. Every attempt carries a reference that Meta returns with its status updates.

The Cloud API has no idempotency key. A send in doubt is retried once, and only when
no status update arrived although the API was up to receive it.

What goes out is decided when the draft moves to sending: inside the window its
buttons if it has any, else its text; outside the window its template (a reminder),
or nothing: it is held.
"""

import asyncio
from collections.abc import Awaitable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

import asyncpg

from app.core import crash_points
from app.core.logging import get_logger
from app.db.repos import conversations, events, heartbeats, outbound, users
from app.db.repos.conversations import Claim
from app.db.repos.heartbeats import Heartbeat
from app.db.repos.outbound import WINDOW_CLOSED_CODE, Outbound
from app.integrations.whatsapp_client import Accepted, Doubtful, NotSent, Rejected, SendOutcome
from app.messaging.content import Button, ListMenu, Template
from app.messaging.parse import OutboundRef

logger = get_logger("messaging.outbound")

# Meta closes the window 24 hours after the user's last message; we stop a little early.
WINDOW = timedelta(hours=23, minutes=55)
MAX_SEND_ATTEMPTS = 5
RETRY_BASE_SECONDS = 5.0  # then 15, 45 and 135 seconds
API_NAME = "api"
API_ALIVE = timedelta(seconds=90)  # the API writes its heartbeat every 30 seconds
STATUS_CATCH_UP = timedelta(minutes=15)  # time for Meta to re-send statuses the API missed
API_DOWN_RECHECK = timedelta(minutes=5)
MAX_DOUBT = timedelta(hours=1)


class Sender(Protocol):
    async def send_text(self, to: str, body: str, *, ref: str | None = None) -> SendOutcome: ...

    async def send_buttons(
        self, to: str, body: str, buttons: Sequence[Button], *, ref: str | None = None
    ) -> SendOutcome: ...

    async def send_list(
        self, to: str, body: str, menu: ListMenu, *, ref: str | None = None
    ) -> SendOutcome: ...

    async def send_template(
        self, to: str, template: Template, *, ref: str | None = None
    ) -> SendOutcome: ...


def _send_call(
    sender: Sender, to: str, row: Outbound, *, window_open: bool, ref: str
) -> Awaitable[SendOutcome]:
    """The call that sends ``row``: its template when the window is closed (``_start``
    only lets that happen for a row that has one), its buttons if it has any, else text."""
    content = row.content
    if not window_open:
        assert content.template is not None
        return sender.send_template(to, content.template, ref=ref)
    if content.buttons:
        return sender.send_buttons(to, row.body, content.buttons, ref=ref)
    if content.menu is not None:
        return sender.send_list(to, row.body, content.menu, ref=ref)
    return sender.send_text(to, row.body, ref=ref)


@dataclass(frozen=True)
class WaitUntil:
    when: datetime


@dataclass(frozen=True)
class Retry:
    pass


@dataclass(frozen=True)
class GiveUp:
    pass


DoubtDecision = WaitUntil | Retry | GiveUp


def decide_doubt(
    *,
    now: datetime,
    sending_at: datetime,
    api: Heartbeat | None,
    doubtful_retries: int,
    newer_reply_went_out: bool,
) -> DoubtDecision:
    """What to do with a send that got no clear answer and no status update.

    A status only reaches us while the API is up. If it was down or restarted since
    the send, wait for Meta to deliver what was missed (at most an hour in all).
    Otherwise the missing status means the message most likely never went out: send
    it once more, unless that was done already or a later message went out meanwhile.
    """
    deadline = sending_at + MAX_DOUBT
    if now < deadline:
        if api is None or now - api.seen_at > API_ALIVE:
            return WaitUntil(min(now + API_DOWN_RECHECK, deadline))
        caught_up = api.started_at + STATUS_CATCH_UP
        if api.started_at > sending_at and caught_up > now:
            return WaitUntil(min(caught_up, deadline))
    if doubtful_retries == 0 and not newer_reply_went_out:
        return Retry()
    return GiveUp()


def retry_wait(attempt: int) -> float | None:
    """Seconds to wait after a failed attempt; None when the attempts are used up."""
    if attempt >= MAX_SEND_ATTEMPTS:
        return None
    return RETRY_BASE_SECONDS * 3 ** (attempt - 1)


async def queue_admin_text(pool: asyncpg.Pool, *, phone: str, body: str) -> int | None:
    """Queue a text from the admin route for an invited or active user.

    Nothing is sent here: the worker sends the draft under the user's lock, like any
    reply. Returns the outbound ID, or None if the number is not a user we serve.
    """
    async with pool.acquire() as conn, conn.transaction():
        user = await users.find(conn, wa_user_id=None, phone=phone)
        if user is None or user.status not in users.SERVED_STATUSES:
            return None
        outbound_id = await outbound.create_draft(conn, user_id=user.id, kind="admin", body=body)
        await conn.execute("SELECT pg_notify($1, $2)", events.INBOX_CHANNEL, str(user.id))
        return outbound_id


@dataclass(frozen=True)
class Outbox:
    """Sends one user's messages while the worker holds ``claim`` on them."""

    pool: asyncpg.Pool
    sender: Sender
    claim: Claim
    phone: str | None
    doubt_grace_seconds: int

    async def send_due(self) -> bool:
        """Send every draft that is due and look at sends in doubt, oldest first.

        Returns False if a message could not go out now (it will be tried again
        later), so the caller knows not to queue more behind it.

        Raises:
            LockLost: another worker took over this user.
        """
        async with self.pool.acquire() as conn:
            rows = await outbound.due(conn, self.claim.user_id)
        for row in rows:
            if row.status == "sending" and not await self._check_doubtful(row):
                continue
            if await self.send(row.id) == "draft":
                return False
        return True

    async def release_held(self) -> int:
        """The user wrote again: replies held for the closed window may go out now."""
        async with conversations.fenced(self.pool, self.claim) as (conn, _):
            return await outbound.release_held(conn, self.claim.user_id)

    async def send(self, outbound_id: int) -> str:
        """Send one draft; returns the status it ended in.

        Raises:
            LockLost: another worker took over this user; nothing was sent.
        """
        row, window_open = await self._start(outbound_id)
        if row is None or row.status != "sending":
            return row.status if row else "gone"
        assert self.phone is not None  # _start fails drafts for users without a phone
        crash_points.reached("after_sending")

        ref = OutboundRef(row.id, row.send_attempt, row.nonce).encode()
        # A send in flight is never abandoned: if this task is cancelled (the lock was
        # lost, or the worker is stopping), wait for Meta's answer and record it first.
        sending = _send_call(self.sender, self.phone, row, window_open=window_open, ref=ref)
        call = asyncio.ensure_future(sending)
        try:
            outcome = await asyncio.shield(call)
        except asyncio.CancelledError:
            await self._record(row, await call)
            raise
        return await self._record(row, outcome)

    async def _start(self, outbound_id: int) -> tuple[Outbound | None, bool]:
        """Fenced: check the window and move the draft to sending.

        Returns the row and whether the window is open. With the window closed, a
        draft that has a template is sent as that template; any other is held.
        """
        async with conversations.fenced(self.pool, self.claim) as (conn, state):
            window_open = state.last_user_message_at is not None and (
                state.now - state.last_user_message_at < WINDOW
            )
            draft = await outbound.get(conn, outbound_id)
            if self.phone is None:
                # Meta's send-by-user-ID is not used yet.
                await outbound.fail_draft(conn, outbound_id, {"not_sent": "user has no phone"})
                logger.error("Outbound %s failed: the user has no phone number", outbound_id)
            elif window_open or (draft is not None and draft.content.template is not None):
                started = await outbound.start_sending(
                    conn, outbound_id, grace_seconds=self.doubt_grace_seconds
                )
                return started, window_open
            else:
                await outbound.hold(conn, outbound_id)
                logger.warning("Outbound %s held: the 24-hour window is closed", outbound_id)
            return await outbound.get(conn, outbound_id), window_open

    async def _record(self, row: Outbound, outcome: SendOutcome) -> str:
        """Not fenced: the message is out or not, whoever holds the lock now."""
        if isinstance(outcome, Accepted):
            crash_points.reached("after_accept")
        async with self.pool.acquire() as conn:
            if isinstance(outcome, Accepted):
                await outbound.record_accepted(
                    conn, row.id, row.send_attempt, outcome.wa_message_id
                )
                return "sent"
            if isinstance(outcome, NotSent):
                wait = retry_wait(row.send_attempt)
                await outbound.record_not_sent(
                    conn, row.id, row.send_attempt, reason=outcome.reason, retry_in_seconds=wait
                )
                level = logger.warning if wait is not None else logger.error
                level(
                    "Outbound %s attempt %s not sent (%s); %s",
                    row.id,
                    row.send_attempt,
                    outcome.reason,
                    f"retry in {wait:.0f} s" if wait is not None else "giving up",
                )
                return "draft" if wait is not None else "failed"
            if isinstance(outcome, Rejected):
                status = await outbound.record_rejected(
                    conn, row.id, row.send_attempt, code=outcome.code, detail=outcome.detail
                )
                if outcome.code == WINDOW_CLOSED_CODE:
                    logger.warning("Outbound %s held: Meta says the window is closed", row.id)
                else:
                    logger.error("Outbound %s rejected by Meta (code %s)", row.id, outcome.code)
                return status or "sending"
        assert isinstance(outcome, Doubtful)
        logger.warning(
            "Outbound %s attempt %s is in doubt (%s); checking after the grace period",
            row.id,
            row.send_attempt,
            outcome.reason,
        )
        return "sending"

    async def _check_doubtful(self, row: Outbound) -> bool:
        """Fenced: decide about a send in doubt. True if it became a draft to send again."""
        assert row.sending_at is not None
        async with conversations.fenced(self.pool, self.claim) as (conn, state):
            decision = decide_doubt(
                now=state.now,
                sending_at=row.sending_at,
                api=await heartbeats.get(conn, API_NAME),
                doubtful_retries=row.doubtful_retries,
                newer_reply_went_out=await outbound.newer_reply_went_out(conn, row.user_id, row.id),
            )
            if isinstance(decision, WaitUntil):
                await outbound.postpone_check(conn, row.id, decision.when)
                return False
            if isinstance(decision, Retry):
                retried = await outbound.retry_doubtful(conn, row.id)
                if retried:
                    logger.warning("Outbound %s got no status: sending it once more", row.id)
                return retried
            if await outbound.give_up(conn, row.id):
                logger.error(
                    "Outbound %s: cannot tell whether it reached the user (marked unknown)", row.id
                )
            return False
