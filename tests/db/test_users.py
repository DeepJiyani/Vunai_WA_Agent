"""The users table: lookup by BSUID or phone, invitations, and the conversations row (D17)."""

import asyncpg
import pytest

from app.db.repos import users
from tests.db.helpers import value


async def conversation_count(db: asyncpg.Connection, user_id: int) -> int:
    return await value(db, "SELECT count(*) FROM conversations WHERE user_id = $1", user_id)


async def test_every_user_gets_a_conversations_row(db: asyncpg.Connection) -> None:
    created = await users.create(db, wa_user_id=None, phone="15550000001")
    invited = await users.invite(db, phone="15550000002")
    assert created is not None
    assert await conversation_count(db, created.id) == 1
    assert await conversation_count(db, invited.id) == 1
    orphans = await db.fetchval(
        "SELECT count(*) FROM users u WHERE NOT EXISTS "
        "(SELECT 1 FROM conversations c WHERE c.user_id = u.id)"
    )
    assert orphans == 0


async def test_a_user_needs_a_phone_or_a_bsuid(db: asyncpg.Connection) -> None:
    with pytest.raises(asyncpg.CheckViolationError):
        await users.create(db, wa_user_id=None, phone=None)


async def test_create_returns_none_when_the_user_already_exists(db: asyncpg.Connection) -> None:
    await users.create(db, wa_user_id=None, phone="15550000001")
    assert await users.create(db, wa_user_id=None, phone="15550000001") is None


async def test_find_prefers_the_bsuid_match(db: asyncpg.Connection) -> None:
    by_phone = await users.create(db, wa_user_id=None, phone="15550000001")
    by_bsuid = await users.create(db, wa_user_id="IN.123", phone=None)
    assert by_phone is not None and by_bsuid is not None
    found = await users.find(db, wa_user_id="IN.123", phone="15550000001")
    assert found is not None and found.id == by_bsuid.id
    found = await users.find(db, wa_user_id=None, phone="15550000001")
    assert found is not None and found.id == by_phone.id
    assert await users.find(db, wa_user_id=None, phone=None) is None


async def test_fill_identity_never_takes_an_owned_value(db: asyncpg.Connection) -> None:
    owner = await users.create(db, wa_user_id="IN.1", phone=None)
    other = await users.create(db, wa_user_id=None, phone="15550000001")
    assert owner is not None and other is not None
    await users.fill_identity(db, other.id, wa_user_id="IN.1", phone="15559999999")
    after = await users.get(db, other.id)
    assert after is not None
    assert after.wa_user_id is None  # IN.1 belongs to another user
    assert after.phone == "15550000001"  # an existing phone is never replaced

    await users.fill_identity(db, owner.id, wa_user_id=None, phone="15552222222")
    filled = await users.get(db, owner.id)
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


async def test_inviting_an_unknown_or_blocked_number(db: asyncpg.Connection) -> None:
    await users.create(db, wa_user_id=None, phone="15550000001")
    assert (await users.invite(db, phone="15550000001")).status == "invited"
    await users.set_status(db, phone="15550000001", status="blocked")
    assert (await users.invite(db, phone="15550000001")).status == "invited"


async def test_deleting_a_user_deletes_their_conversation(db: asyncpg.Connection) -> None:
    user = await users.invite(db, phone="15550000001")
    await db.execute("DELETE FROM users WHERE id = $1", user.id)
    assert await conversation_count(db, user.id) == 0


async def test_silent_unknown_users_are_deleted(db: asyncpg.Connection) -> None:
    old = await users.create(db, wa_user_id=None, phone="15550000001")
    new = await users.create(db, wa_user_id=None, phone="15550000002")
    invited = await users.invite(db, phone="15550000003")
    assert old is not None and new is not None
    await db.execute(
        "UPDATE conversations SET last_user_message_at = now() - interval '40 days' "
        "WHERE user_id = ANY($1::bigint[])",
        [old.id, invited.id],
    )
    assert await users.delete_silent_unknown(db, days=30) == 1
    assert await users.get(db, old.id) is None
    assert await users.get(db, new.id) is not None
    assert await users.get(db, invited.id) is not None


async def test_list_all_includes_last_message_time(db: asyncpg.Connection) -> None:
    user = await users.invite(db, phone="15550000001")
    summaries = await users.list_all(db)
    assert [s.user.id for s in summaries] == [user.id]
    assert summaries[0].last_user_message_at is None
