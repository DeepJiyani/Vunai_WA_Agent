"""The users table: lookup by BSUID or phone, invitations, and the conversations row (D17)."""

import asyncpg
import pytest

from app.db.repos import users
from tests.db.helpers import add_bsuid_user, value


async def conversation_count(db: asyncpg.Connection, user_id: int) -> int:
    return await value(db, "SELECT count(*) FROM conversations WHERE user_id = $1", user_id)


async def test_every_user_gets_a_conversations_row(db: asyncpg.Connection) -> None:
    invited = await users.invite(db, phone="15550000002")
    by_bsuid = await add_bsuid_user(db, "IN.9")
    assert await conversation_count(db, invited.id) == 1
    assert await conversation_count(db, by_bsuid) == 1


async def test_a_user_needs_a_phone_or_a_bsuid(db: asyncpg.Connection) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        await db.execute("INSERT INTO users (status) VALUES ('invited')")


async def test_find_prefers_the_bsuid_match(db: asyncpg.Connection) -> None:
    by_phone = await users.invite(db, phone="15550000001")
    by_bsuid = await add_bsuid_user(db, "IN.123")
    found = await users.find(db, wa_user_id="IN.123", phone="15550000001")
    assert found is not None and found.id == by_bsuid
    found = await users.find(db, wa_user_id=None, phone="15550000001")
    assert found is not None and found.id == by_phone.id
    assert await users.find(db, wa_user_id=None, phone=None) is None


async def test_fill_identity_never_takes_an_owned_value(db: asyncpg.Connection) -> None:
    owner = await add_bsuid_user(db, "IN.1")
    other = await users.invite(db, phone="15550000001")
    await users.fill_identity(db, other.id, wa_user_id="IN.1", phone="15559999999")
    after = await users.get(db, other.id)
    assert after is not None
    assert after.wa_user_id is None  # IN.1 belongs to another user
    assert after.phone == "15550000001"  # an existing phone is never replaced

    await users.fill_identity(db, owner, wa_user_id=None, phone="15552222222")
    filled = await users.get(db, owner)
    assert filled is not None and filled.phone == "15552222222"


async def test_invited_user_becomes_active_once(db: asyncpg.Connection) -> None:
    invited = await users.invite(db, phone="15550000001", display_name="Meera", language="gu")
    assert invited.status == "invited"
    assert await users.activate_if_invited(db, invited.id) == "active"
    assert await users.activate_if_invited(db, invited.id) == "active"


async def test_inviting_keeps_an_active_user_active(db: asyncpg.Connection) -> None:
    user = await users.invite(db, phone="15550000001")
    await users.activate_if_invited(db, user.id)
    again = await users.invite(db, phone="15550000001", language="hi")
    assert again.status == "active" and again.language == "hi"


async def test_inviting_a_blocked_number_again(db: asyncpg.Connection) -> None:
    await users.invite(db, phone="15550000001")
    await users.set_status(db, phone="15550000001", status="blocked")
    assert (await users.invite(db, phone="15550000001")).status == "invited"


async def test_deleting_a_user_deletes_their_conversation(db: asyncpg.Connection) -> None:
    user = await users.invite(db, phone="15550000001")
    await db.execute("DELETE FROM users WHERE id = $1", user.id)
    assert await conversation_count(db, user.id) == 0


async def test_list_all_includes_last_message_time(db: asyncpg.Connection) -> None:
    user = await users.invite(db, phone="15550000001")
    summaries = await users.list_all(db)
    assert [s.user.id for s in summaries] == [user.id]
    assert summaries[0].last_user_message_at is None
