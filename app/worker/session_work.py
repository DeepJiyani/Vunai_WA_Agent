"""Session work for a claimed user: close one session that is due.

The claim query finds a user with a due session once they have been quiet for two
minutes, after every waiting message and reply. Every path here either closes the
session or moves its next try forward, so a session is never claimed again and again.
"""

from datetime import timedelta
from typing import TYPE_CHECKING

from app.bot.language import detect_script
from app.core.logging import get_logger
from app.db.repos import conversations, events, messages, sessions, users
from app.db.repos.conversations import Claim

if TYPE_CHECKING:
    from app.worker.turn import TurnDeps

logger = get_logger("worker.session")

# A due session is closed only when the user has written nothing for this long, so
# the close does not delay a reply to someone who has just come back.
CLOSE_QUIET_SECONDS = 120.0
# A user who typed fewer letters than this in a whole session ("ok", "hi") told us nothing.
MIN_LETTERS_TO_LEARN = 20
# Until the summary and the facts are built (build step 10), a session that has
# something to learn waits, with its messages in the raw history.
LEARNING_NOT_BUILT_WAIT = timedelta(hours=1)


def worth_learning(user_texts: list[str]) -> bool:
    """Whether the user wrote enough in a session for a summary and facts."""
    letters = sum(detect_script(text).letters for text in user_texts)
    return letters >= MIN_LETTERS_TO_LEARN


async def close_due_session(deps: "TurnDeps", claim: Claim) -> float:
    """Close one due session of the claimed user, or move its next try.

    Returns the seconds to leave the user alone afterwards.

    Raises:
        LockLost: another worker took over; nothing was written.
    """
    async with conversations.fenced(deps.pool, claim) as (conn, state):
        session = await sessions.next_due(conn, claim.user_id)
        if session is None:
            return 0
        if await events.pending(conn, claim.user_id, limit=1):
            return 0  # a message came in meanwhile: it is answered first
        user = await users.get(conn, claim.user_id)
        reason = None
        if user is None or user.status not in users.SERVED_STATUSES:
            reason = "user is not served"
        elif not worth_learning(await messages.user_texts(conn, session.id)):
            reason = "nothing to learn"
        if reason is not None:
            await sessions.close(conn, session.id, summary=None, error=reason)
            logger.info("User %s: session %s closed (%s)", claim.user_id, session.id, reason)
            return 0
        await sessions.postpone_close(
            conn, session.id, close_after=state.now + LEARNING_NOT_BUILT_WAIT, failed=False
        )
    return 0
