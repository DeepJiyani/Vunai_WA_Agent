"""The ``outbound_messages`` table: every message we send, and where it stands.

draft -> sending -> sent -> delivered -> read, or failed, held (outside the 24-hour
window) or unknown (a doubtful send we gave up on). Status only ever moves forward.
"""

from typing import Any

from app.db.pool import Connection

WINDOW_CLOSED_CODE = 131047  # Meta: more than 24 hours since the user's last message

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
