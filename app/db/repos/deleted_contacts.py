"""The ``deleted_contacts`` table: numbers whose owner asked for their data to be deleted.

It holds keyed hashes only (see ``app.messaging.privacy``), never a number, and it
outlives the user's row: its one job is to stop that number being invited again by
mistake.
"""

from app.db.pool import Connection


async def add(conn: Connection, *, phone_hash: str | None, wa_user_hash: str | None) -> None:
    """Remember the deleted user's identifiers. A hash that is already there is kept."""
    if phone_hash is None and wa_user_hash is None:
        raise ValueError("a deleted contact needs a phone hash or a user-ID hash")
    await conn.execute(
        "INSERT INTO deleted_contacts (phone_hash, wa_user_hash) VALUES ($1, $2) "
        "ON CONFLICT DO NOTHING",
        phone_hash,
        wa_user_hash,
    )


async def exists(
    conn: Connection, *, phone_hash: str | None = None, wa_user_hash: str | None = None
) -> bool:
    """Whether either identifier belongs to someone who asked for deletion."""
    found = await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM deleted_contacts WHERE phone_hash = $1 OR wa_user_hash = $2)",
        phone_hash,
        wa_user_hash,
    )
    return bool(found)


async def remove(conn: Connection, *, phone_hash: str) -> int:
    """Forget the marker of a number that is invited again on purpose; returns rows removed."""
    status = await conn.execute("DELETE FROM deleted_contacts WHERE phone_hash = $1", phone_hash)
    return int(status.rsplit(" ", 1)[-1])
