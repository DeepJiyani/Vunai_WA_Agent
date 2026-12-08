"""Saving webhook events (D1, D10, D11, D15 and status updates), through the real route."""

import asyncio
import json
import logging
from pathlib import Path

import asyncpg
import pytest
from httpx import AsyncClient

from app.db.repos import users
from scripts import _webhooks as wh
from tests.db.helpers import add_bsuid_user, row, value

URL = "/api/v1/whatsapp/webhook"
SECRET = "test_app_secret_abc123"  # mock_settings.WHATSAPP_APP_SECRET
FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


async def post(client: AsyncClient, body: dict | bytes) -> dict:
    raw = body if isinstance(body, bytes) else wh.encode(body)
    response = await client.post(URL, content=raw, headers=wh.signed_headers(raw, SECRET))
    assert response.status_code == 200, response.text
    return response.json()["data"]


async def count(db: asyncpg.Connection, sql: str, *args: object) -> int:
    return await value(db, f"SELECT count(*) FROM {sql}", *args)


async def test_active_users_message_is_saved_with_an_inbox_event(
    db_client: AsyncClient, db: asyncpg.Connection
) -> None:
    user = await users.invite(db, phone=wh.TEST_PHONE)
    await users.activate_if_invited(db, user.id)
    item = wh.message_item(text="kem cho", reply_to="wamid.Q1")
    data = await post(db_client, wh.messages_body(item))
    assert data == {"status": "received", "messages": 1, "saved": 1, "ignored": 0, "statuses": 0}

    record = await row(db, "SELECT * FROM messages WHERE wa_message_id = $1", item["id"])
    assert record["user_id"] == user.id and record["role"] == "user"
    assert record["text"] == "kem cho" and record["reply_to_wa_id"] == "wamid.Q1"
    event = await row(db, "SELECT * FROM events WHERE message_id = $1", record["id"])
    assert event["kind"] == "message" and event["processed_at"] is None
    last = await value(
        db, "SELECT last_user_message_at FROM conversations WHERE user_id = $1", user.id
    )
    assert last == record["sent_at"]


async def test_duplicate_webhook_is_saved_once(
    db_client: AsyncClient, db: asyncpg.Connection
) -> None:
    await users.invite(db, phone=wh.TEST_PHONE)
    body = wh.messages_body(wh.message_item(text="hi"))
    assert (await post(db_client, body))["saved"] == 1
    assert (await post(db_client, body))["saved"] == 0
    assert await count(db, "messages") == 1
    assert await count(db, "events") == 1


async def test_invited_user_becomes_active_with_the_first_message(
    db_client: AsyncClient, db: asyncpg.Connection
) -> None:
    user = await users.invite(db, phone=wh.TEST_PHONE)
    await post(db_client, wh.messages_body(wh.message_item(text="hello")))
    after = await users.get(db, user.id)
    assert after is not None and after.status == "active"
    assert await count(db, "events WHERE kind = 'message'") == 1


async def test_a_number_that_was_never_invited_leaves_no_trace(
    db_client: AsyncClient, db: asyncpg.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    item = wh.message_item(text="કેમ છો, આ શું છે?")
    with caplog.at_level(logging.DEBUG):
        data = await post(db_client, wh.messages_body(item))
    assert data == {"status": "received", "messages": 1, "saved": 0, "ignored": 1, "statuses": 0}
    for table in ("users", "messages", "events", "outbound_messages"):
        assert await count(db, table) == 0
    assert item["id"] not in caplog.text and wh.TEST_PHONE[-4:] not in caplog.text


async def test_a_blocked_user_is_ignored(db_client: AsyncClient, db: asyncpg.Connection) -> None:
    await users.invite(db, phone=wh.TEST_PHONE)
    await users.set_status(db, phone=wh.TEST_PHONE, status="blocked")
    data = await post(db_client, wh.messages_body(wh.message_item(text="secret")))
    assert data["ignored"] == 1
    assert await count(db, "messages") == 0 and await count(db, "events") == 0


async def test_a_user_known_by_bsuid_is_served_without_a_phone(
    db_client: AsyncClient, db: asyncpg.Connection
) -> None:
    user_id = await add_bsuid_user(db, "IN.ABC")
    item = wh.message_item(phone=None, wa_user_id="IN.ABC")
    assert (await post(db_client, wh.envelope({"messages": [item]})))["saved"] == 1
    assert await value(db, "SELECT user_id FROM messages") == user_id

    stranger = wh.message_item(phone=None, wa_user_id="IN.NOBODY")
    assert (await post(db_client, wh.envelope({"messages": [stranger]})))["ignored"] == 1


async def test_bsuid_is_added_when_an_invited_number_shows_it(
    db_client: AsyncClient, db: asyncpg.Connection
) -> None:
    await users.invite(db, phone=wh.TEST_PHONE)
    await post(db_client, wh.messages_body(wh.message_item(wa_user_id="IN.A")))
    user = await users.find(db, wa_user_id="IN.A", phone=None)
    assert user is not None and user.phone == wh.TEST_PHONE
    assert await count(db, "users") == 1


async def test_identifier_owned_by_another_user_is_not_a_503_loop(
    db_client: AsyncClient, db: asyncpg.Connection
) -> None:
    other = await add_bsuid_user(db, "IN.OTHER")
    await users.invite(db, phone=wh.TEST_PHONE)
    # The message names our phone user but carries the other user's BSUID: the BSUID
    # match wins, and the phone is not moved away from its owner.
    await post(db_client, wh.messages_body(wh.message_item(wa_user_id="IN.OTHER")))
    assert await count(db, "users") == 2
    assert await value(db, "SELECT user_id FROM messages") == other


async def test_bad_item_next_to_a_good_one(db_client: AsyncClient, db: asyncpg.Connection) -> None:
    await users.invite(db, phone=wh.TEST_PHONE)
    good = wh.message_item(text="good")
    data = await post(db_client, wh.messages_body(good, {"timestamp": "1", "type": "text"}))
    assert data["saved"] == 1


async def test_message_text_is_never_logged(
    db_client: AsyncClient, db: asyncpg.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    await users.invite(db, phone="15551234567")
    body = (FIXTURES / "webhook_text_message.json").read_bytes()
    with caplog.at_level(logging.DEBUG):
        await post(db_client, body)
    assert "wamid.TEST_TEXT_0001" in caplog.text and "...4567" in caplog.text
    assert "યાદ" not in caplog.text and "15551234567" not in caplog.text


async def test_burst_from_a_newly_invited_number_is_all_saved(
    db_client: AsyncClient, db: asyncpg.Connection
) -> None:
    user = await users.invite(db, phone=wh.TEST_PHONE)
    bodies = [wh.messages_body(wh.message_item(text=f"m{i}")) for i in range(5)]
    await asyncio.gather(*(post(db_client, body) for body in bodies))
    assert await count(db, "messages") == 5 and await count(db, "events") == 5
    after = await users.get(db, user.id)
    assert after is not None and after.status == "active"


async def test_locked_conversation_answers_503_quickly(
    db_client: AsyncClient, db: asyncpg.Connection
) -> None:
    """A busy conversation row gives a quick 503 (Meta retries), never a hang."""
    user = await users.invite(db, phone=wh.TEST_PHONE)
    await db.execute("BEGIN")
    await db.execute("SELECT 1 FROM conversations WHERE user_id = $1 FOR UPDATE", user.id)
    try:
        raw = wh.encode(wh.messages_body(wh.message_item(text="hi")))
        response = await asyncio.wait_for(
            db_client.post(URL, content=raw, headers=wh.signed_headers(raw, SECRET)), timeout=5
        )
        assert response.status_code == 503
    finally:
        await db.execute("ROLLBACK")


async def _sent_reply(db: asyncpg.Connection, user_id: int, **values: object) -> int:
    columns = ", ".join(["user_id", "kind", "body", *values])
    params = ", ".join(f"${i}" for i in range(1, len(values) + 4))
    return await value(
        db,
        f"INSERT INTO outbound_messages ({columns}) VALUES ({params}) RETURNING id",
        user_id,
        "reply",
        "hello",
        *values.values(),
    )


async def status_of(db: asyncpg.Connection, outbound_id: int) -> str:
    return await value(db, "SELECT status FROM outbound_messages WHERE id = $1", outbound_id)


async def test_status_updates_only_move_forward(
    db_client: AsyncClient, db: asyncpg.Connection
) -> None:
    user = await users.invite(db, phone=wh.TEST_PHONE)
    out = await _sent_reply(db, user.id, status="sent", wa_message_id="wamid.OUT1")
    for status in ("read", "delivered", "sent"):
        await post(
            db_client, wh.statuses_body(wh.status_item(message_id="wamid.OUT1", status=status))
        )
        assert await status_of(db, out) == "read"


async def test_status_matched_by_our_reference_records_the_message_id(
    db_client: AsyncClient, db: asyncpg.Connection
) -> None:
    user = await users.invite(db, phone=wh.TEST_PHONE)
    out = await _sent_reply(db, user.id, status="sending", send_attempt=1, nonce="n1")
    item = wh.status_item(message_id="wamid.NEW", status="sent", ref=f"ob:{out}:1:n1")
    await post(db_client, wh.statuses_body(item))
    record = await row(db, "SELECT status, wa_message_id FROM outbound_messages WHERE id = $1", out)
    assert record["status"] == "sent" and record["wa_message_id"] == "wamid.NEW"


async def test_late_status_for_an_earlier_attempt_changes_nothing(
    db_client: AsyncClient, db: asyncpg.Connection
) -> None:
    user = await users.invite(db, phone=wh.TEST_PHONE)
    out = await _sent_reply(db, user.id, status="sending", send_attempt=2, nonce="n1")
    item = wh.status_item(
        message_id="wamid.OLD", status="failed", ref=f"ob:{out}:1:n1", error_code=131047
    )
    await post(db_client, wh.statuses_body(item))
    assert await status_of(db, out) == "sending"


async def test_failed_outside_the_window_is_held(
    db_client: AsyncClient, db: asyncpg.Connection
) -> None:
    user = await users.invite(db, phone=wh.TEST_PHONE)
    out = await _sent_reply(db, user.id, status="sent", wa_message_id="wamid.OUT2")
    item = wh.status_item(message_id="wamid.OUT2", status="failed", error_code=131047)
    await post(db_client, wh.statuses_body(item))
    record = await row(db, "SELECT status, error FROM outbound_messages WHERE id = $1", out)
    assert record["status"] == "held" and record["error"]["code"] == 131047


async def test_other_failure_is_failed(db_client: AsyncClient, db: asyncpg.Connection) -> None:
    user = await users.invite(db, phone=wh.TEST_PHONE)
    out = await _sent_reply(db, user.id, status="sent", wa_message_id="wamid.OUT3")
    item = wh.status_item(message_id="wamid.OUT3", status="failed", error_code=131026)
    await post(db_client, wh.statuses_body(item))
    assert await status_of(db, out) == "failed"


async def test_status_for_a_message_we_do_not_know_is_ignored(db_client: AsyncClient) -> None:
    data = await post(db_client, wh.statuses_body(wh.status_item(message_id="wamid.ELSE")))
    assert data["statuses"] == 1


async def test_status_fixture_from_phase_0(db_client: AsyncClient) -> None:
    body = json.loads((FIXTURES / "webhook_status.json").read_text(encoding="utf-8"))
    assert (await post(db_client, body))["statuses"] == 1
