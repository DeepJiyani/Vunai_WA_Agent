"""One-time links (Phase 7): ``<PUBLIC_BASE_URL>/l/<token>``.

The token is 32 random bytes; only its SHA-256 is stored. A link belongs to one user,
works for ``LINK_TTL_MINUTES``, and is used by the button on its page, never by opening
it, so a link preview cannot use it up.
"""

import hashlib
import secrets
from dataclasses import dataclass

from app.db.pool import Connection
from app.db.repos import links
from app.db.repos.links import Purpose

PATH = "/l/"
STATE_PATH = "/connect/google/callback"


class TooManyLinks(Exception):
    """The user asked for more links today than allowed."""


@dataclass(frozen=True)
class NewLink:
    url: str
    minutes: int


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def new_token() -> str:
    return secrets.token_urlsafe(32)


async def make(
    conn: Connection,
    *,
    user_id: int,
    purpose: Purpose,
    language: str,
    base_url: str,
    minutes: int,
    per_day: int,
) -> NewLink:
    """A new link for this user. Raises TooManyLinks past ``per_day``."""
    if await links.made_today(conn, user_id) >= per_day:
        raise TooManyLinks()
    token = new_token()
    await links.add(
        conn,
        user_id=user_id,
        purpose=purpose,
        token_hash=token_hash(token),
        language=language,
        minutes=minutes,
    )
    return NewLink(url=f"{base_url.rstrip('/')}{PATH}{token}", minutes=minutes)
