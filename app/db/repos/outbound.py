"""The ``outbound_messages`` table: every message we send, and where it stands.

draft -> sending -> sent -> delivered -> read, or failed, held (outside the 24-hour
window) or unknown (a doubtful send we gave up on). Status only ever moves forward.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, cast

import asyncpg

from app.db.pool import Connection
from app.messaging.content import Content

WINDOW_CLOSED_CODE = 131047  # Meta: more than 24 hours since the user's last message

Kind = Literal["reply", "fallback", "notice", "admin", "reminder"]
_COLUMNS = (
    "id, user_id, kind, body, status, send_attempt, nonce, doubtful_retries, sending_at, "
    "check_after, content"
)


@dataclass(frozen=True)
class Outbound:
    id: int
    user_id: int
    kind: str
    body: str
    status: str
    send_attempt: int
    nonce: str
    doubtful_retries: int
    sending_at: datetime | None
    check_after: datetime | None
    content: Content = Content()  # buttons, and a template for a closed window


def _outbound(row: asyncpg.Record) -> Outbound:
    values = dict(row)
    return Outbound(**{**values, "content": Content.from_json(values["content"])})


# How far along a status is; an update may only move a row to a higher rank.
_RANK_SQL = """CASE {col} WHEN 'draft' THEN 0 WHEN 'sending' THEN 1 WHEN 'unknown' THEN 1
                         WHEN 'sent' THEN 2 WHEN 'delivered' THEN 3 WHEN 'read' THEN 4
                         ELSE 99 END"""


async def apply_status(
    conn: Connection,
    *,
    wa_message_id: str,
    status: str,
    ref: tuple[int, int, str] | None,
    error_code: int | None,
    error: dict[str, Any] | None,
) -> str | None:
    """Apply a status webhook; returns the row's new status, or None if nothing changed.

    The row is matched by Meta's message ID, or by our reference (outbound ID, attempt,
    nonce), which is unique per attempt: a late status for an earlier attempt matches
    nothing. 'failed' with code 131047 means the 24-hour window had closed: the reply
    is held until the user writes again.
    """
    ref_id, ref_attempt, ref_nonce = ref if ref else (None, None, None)
    return await conn.fetchval(
        f"""
        UPDATE outbound_messages o
        SET status = CASE WHEN $2 <> 'failed' THEN $2
                          WHEN $6::int = {WINDOW_CLOSED_CODE} THEN 'held'
                          ELSE 'failed' END,
            wa_message_id = COALESCE(o.wa_message_id, $1),
            error = CASE WHEN $2 = 'failed' THEN $7::jsonb ELSE o.error END,
            check_after = NULL,
            updated_at = now()
        WHERE ((o.id = $3 AND o.send_attempt = $4 AND o.nonce = $5) OR o.wa_message_id = $1)
          AND CASE WHEN $2 = 'failed'
                   THEN o.status IN ('draft', 'sending', 'unknown', 'sent')
                   ELSE {_RANK_SQL.format(col="o.status")} < {_RANK_SQL.format(col="$2")}
              END
        RETURNING o.status
        """,
        wa_message_id,
        status,
        ref_id,
        ref_attempt,
        ref_nonce,
        error_code,
        error,
    )


async def create_draft(
    conn: Connection,
    *,
    user_id: int,
    kind: Kind,
    body: str,
    message_id: int | None = None,
    content: Content | None = None,
) -> int:
    """Save a message to send. Nothing goes out until the draft is moved to sending.

    ``body`` is the text; ``content`` may add buttons and a template for when the
    window is closed.
    """
    outbound_id = await conn.fetchval(
        "INSERT INTO outbound_messages (user_id, message_id, kind, body, content) "
        "VALUES ($1, $2, $3, $4, $5) RETURNING id",
        user_id,
        message_id,
        kind,
        body,
        content.to_json() if content else None,
    )
    return cast(int, outbound_id)


async def get(conn: Connection, outbound_id: int) -> Outbound | None:
    row = await conn.fetchrow(
        f"SELECT {_COLUMNS} FROM outbound_messages WHERE id = $1", outbound_id
    )
    return _outbound(row) if row else None


async def due(conn: Connection, user_id: int) -> list[Outbound]:
    """Drafts due to be sent and sends in doubt due for a check, oldest first."""
    rows = await conn.fetch(
        f"""
        SELECT {_COLUMNS} FROM outbound_messages
        WHERE user_id = $1
          AND ((status = 'draft' AND next_attempt_at <= now())
               OR (status = 'sending' AND check_after <= now()))
        ORDER BY id
        """,
        user_id,
    )
    return [_outbound(r) for r in rows]


async def start_sending(
    conn: Connection, outbound_id: int, *, grace_seconds: int
) -> Outbound | None:
    """Move a draft to sending as a new attempt; None if it is no longer a draft.

    ``check_after`` is set now, so even a crash right after the commit leaves a time
    at which the send is looked at again.
    """
    row = await conn.fetchrow(
        f"""
        UPDATE outbound_messages
        SET status = 'sending', send_attempt = send_attempt + 1, sending_at = now(),
            check_after = now() + make_interval(secs => $2), updated_at = now()
        WHERE id = $1 AND status = 'draft'
        RETURNING {_COLUMNS}
        """,
        outbound_id,
        grace_seconds,
    )
    return _outbound(row) if row else None


async def hold(conn: Connection, outbound_id: int) -> None:
    """A draft that cannot go out because the 24-hour window is closed."""
    await conn.execute(
        "UPDATE outbound_messages SET status = 'held', updated_at = now() "
        "WHERE id = $1 AND status = 'draft'",
        outbound_id,
    )


async def fail_draft(conn: Connection, outbound_id: int, error: dict[str, Any]) -> None:
    await conn.execute(
        "UPDATE outbound_messages SET status = 'failed', error = $2, updated_at = now() "
        "WHERE id = $1 AND status = 'draft'",
        outbound_id,
        error,
    )


async def record_accepted(
    conn: Connection, outbound_id: int, attempt: int, wa_message_id: str | None
) -> None:
    """Meta took this attempt. A status update may already have moved the row further."""
    await conn.execute(
        """
        UPDATE outbound_messages
        SET status = CASE WHEN status = 'sending' THEN 'sent' ELSE status END,
            wa_message_id = COALESCE(wa_message_id, $3),
            check_after = CASE WHEN status = 'sending' THEN NULL ELSE check_after END,
            updated_at = now()
        WHERE id = $1 AND send_attempt = $2
          AND status IN ('sending', 'sent', 'delivered', 'read')
        """,
        outbound_id,
        attempt,
        wa_message_id,
    )


async def record_not_sent(
    conn: Connection,
    outbound_id: int,
    attempt: int,
    *,
    reason: str,
    retry_in_seconds: float | None,
) -> None:
    """This attempt certainly did not go out: back to draft for later, or failed."""
    await conn.execute(
        """
        UPDATE outbound_messages
        SET status = CASE WHEN $4::float8 IS NULL THEN 'failed' ELSE 'draft' END,
            next_attempt_at = now() + make_interval(secs => COALESCE($4::float8, 0)),
            check_after = NULL, error = jsonb_build_object('not_sent', $3::text),
            updated_at = now()
        WHERE id = $1 AND send_attempt = $2 AND status = 'sending'
        """,
        outbound_id,
        attempt,
        reason,
        retry_in_seconds,
    )


async def record_rejected(
    conn: Connection, outbound_id: int, attempt: int, *, code: int | None, detail: dict[str, Any]
) -> str | None:
    """Meta refused this attempt: held if the 24-hour window was closed, else failed."""
    return await conn.fetchval(
        f"""
        UPDATE outbound_messages
        SET status = CASE WHEN $3::int = {WINDOW_CLOSED_CODE} THEN 'held' ELSE 'failed' END,
            check_after = NULL, error = $4, updated_at = now()
        WHERE id = $1 AND send_attempt = $2 AND status = 'sending'
        RETURNING status
        """,
        outbound_id,
        attempt,
        code,
        detail,
    )


async def postpone_check(conn: Connection, outbound_id: int, until: datetime) -> None:
    await conn.execute(
        "UPDATE outbound_messages SET check_after = $2, updated_at = now() "
        "WHERE id = $1 AND status = 'sending'",
        outbound_id,
        until,
    )


async def retry_doubtful(conn: Connection, outbound_id: int) -> bool:
    """Give a send in doubt one more attempt; False if a status settled it meanwhile."""
    result = await conn.execute(
        """
        UPDATE outbound_messages
        SET status = 'draft', doubtful_retries = doubtful_retries + 1, next_attempt_at = now(),
            check_after = NULL, updated_at = now()
        WHERE id = $1 AND status = 'sending'
        """,
        outbound_id,
    )
    return result.endswith(" 1")


async def give_up(conn: Connection, outbound_id: int) -> bool:
    """We will never know whether this send arrived."""
    result = await conn.execute(
        "UPDATE outbound_messages SET status = 'unknown', check_after = NULL, updated_at = now() "
        "WHERE id = $1 AND status = 'sending'",
        outbound_id,
    )
    return result.endswith(" 1")


async def newer_reply_went_out(conn: Connection, user_id: int, outbound_id: int) -> bool:
    """Whether a later message to this user was sent (a retry now would arrive out of order)."""
    found = await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM outbound_messages WHERE user_id = $1 AND id > $2 "
        "AND status IN ('sending', 'sent', 'delivered', 'read'))",
        user_id,
        outbound_id,
    )
    return bool(found)


async def release_held(conn: Connection, user_id: int) -> int:
    """The user wrote again, so the window is open: held replies become drafts."""
    result = await conn.execute(
        "UPDATE outbound_messages "
        "SET status = 'draft', next_attempt_at = now(), updated_at = now() "
        "WHERE user_id = $1 AND status = 'held'",
        user_id,
    )
    return int(result.split()[-1])


async def seconds_until_retry(conn: Connection, user_id: int) -> float:
    """How long until the user's earliest waiting draft may be tried again (0 if none waits)."""
    wait = await conn.fetchval(
        """
        SELECT extract(epoch FROM min(next_attempt_at) - now())::float8
        FROM outbound_messages
        WHERE user_id = $1 AND status = 'draft'
        """,
        user_id,
    )
    return max(0.0, wait or 0.0)


async def cancel_open(conn: Connection, user_id: int) -> None:
    """Close everything still waiting to go to a user we no longer serve."""
    await conn.execute(
        """
        UPDATE outbound_messages
        SET status = CASE WHEN status = 'sending' THEN 'unknown' ELSE 'failed' END,
            check_after = NULL, updated_at = now(),
            error = jsonb_build_object('not_sent', 'user is not served')
        WHERE user_id = $1 AND status IN ('draft', 'held', 'sending')
        """,
        user_id,
    )


async def delete_older_than(conn: Connection, *, days: int) -> int:
    """Retention: delete the fixed texts and admin messages older than this. A reply
    is deleted together with its message in the history.

    The status does not matter: what has not gone out by then is not sent any more.
    """
    result = await conn.execute(
        """
        DELETE FROM outbound_messages
        WHERE message_id IS NULL AND created_at < now() - make_interval(days => $1)
        """,
        days,
    )
    return int(result.split()[-1])
