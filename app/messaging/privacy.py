"""Deleting a user for good, and the marker that is left behind.

The marker is a keyed hash (HMAC-SHA256) of the phone number, and of Meta's user ID
if we know it. A plain hash of a phone number could be reversed by trying every
number; with a key that is not in the database it cannot. Its one job: the number
is not invited again by mistake.
"""

import hashlib
import hmac

from app.db.pool import Connection
from app.db.repos import deleted_contacts, users
from app.db.repos.users import User


def contact_hash(value: str, key: str) -> str:
    """The keyed hash of a phone number or user ID. The value cannot be read from it."""
    if not key:
        raise ValueError("DATA_HASH_KEY is not set")
    return hmac.new(key.encode("utf-8"), value.encode("utf-8"), hashlib.sha256).hexdigest()


async def delete_user(conn: Connection, user: User, *, hash_key: str) -> None:
    """Write the marker and delete the user with everything stored about them.

    Every table that holds a user's data is deleted with the ``users`` row (the
    table rule: ON DELETE CASCADE). The model-call counters stay, without the user's
    ID. Run it in one transaction.
    """
    phone_hash = contact_hash(user.phone, hash_key) if user.phone else None
    wa_user_hash = contact_hash(user.wa_user_id, hash_key) if user.wa_user_id else None
    if phone_hash or wa_user_hash:
        await deleted_contacts.add(conn, phone_hash=phone_hash, wa_user_hash=wa_user_hash)
    await users.delete(conn, user.id)
