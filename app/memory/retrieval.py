"""What the bot remembers about a user that may go into a reply.

Facts about who the user is and how they want to be answered are always offered.
The other facts are offered most important first; the context builder keeps what
fits their part of the token budget.
"""

from dataclasses import dataclass

from app.db.pool import Connection
from app.db.repos import memories


@dataclass(frozen=True)
class Recalled:
    profile: list[str]  # who the user is, and their preferences
    memories: list[str]  # everything else


async def recall(conn: Connection, user_id: int) -> Recalled:
    """The user's facts for one reply, each list most important first."""
    facts = await memories.list_for_user(conn, user_id)
    return Recalled(
        profile=[fact.text for fact in facts if fact.kind != "fact"],
        memories=[fact.text for fact in facts if fact.kind == "fact"],
    )
