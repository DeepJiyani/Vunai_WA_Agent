"""Webhook parsing, item by item (U1, U2)."""

import json
from pathlib import Path

import pytest

from app.messaging.parse import InboundMessage, OutboundRef, parse_webhook
from scripts import _webhooks as wh

FIXTURES = Path(__file__).parent.parent / "fixtures"


def only_message(body: dict) -> InboundMessage:
    parsed = parse_webhook(body)
    assert parsed is not None and len(parsed.messages) == 1
    return parsed.messages[0]


def test_text_message_from_the_recorded_fixture() -> None:
    raw = json.loads((FIXTURES / "webhook_text_message.json").read_text(encoding="utf-8"))
    message = only_message(raw)
    assert message.type == "text" and message.text
    assert message.phone == "15551234567"
    assert message.wa_message_id == "wamid.TEST_TEXT_0001"
    assert message.sent_at.tzinfo is not None
    assert message.is_text_like


@pytest.mark.parametrize(
    ("kind", "expected_type", "text_like"),
    [
        ("text", "text", True),
        ("interactive", "interactive", True),
        ("list", "interactive", True),
        ("button", "button", True),
        ("image", "image", False),
        ("video", "video", False),
        ("document", "document", False),
        ("audio", "audio", False),
        ("sticker", "sticker", False),
        ("reaction", "reaction", False),
    ],
)
def test_every_message_type(kind: str, expected_type: str, text_like: bool) -> None:
    message = only_message(wh.messages_body(wh.message_item(kind=kind, text="Show")))
    assert message.type == expected_type
    assert message.is_text_like is text_like


def test_button_and_list_replies_carry_their_ids() -> None:
    button = only_message(wh.messages_body(wh.message_item(kind="interactive", text="Yes")))
    assert button.text == "Yes" and button.details["reply_id"] == "b1"
    tap = only_message(wh.messages_body(wh.message_item(kind="button", text="Show")))
    assert tap.text == "Show" and tap.details["payload"] == "PAYLOAD_1"


def test_media_keeps_its_caption_and_reaction_its_target() -> None:
    image = only_message(wh.messages_body(wh.message_item(kind="image", text="my bill")))
    assert image.text == "my bill" and image.details["media_id"] == "MEDIA_1"
    reaction = only_message(
        wh.messages_body(wh.message_item(kind="reaction", reply_to="wamid.OUT1"))
    )
    assert reaction.details == {"emoji": "\U0001f44d", "message_id": "wamid.OUT1"}


def test_quoted_reply_records_the_quoted_message() -> None:
    message = only_message(wh.messages_body(wh.message_item(text="this one", reply_to="wamid.Q")))
    assert message.reply_to_wa_id == "wamid.Q"


def test_username_user_without_a_phone_number() -> None:
    item = wh.message_item(phone=None, wa_user_id="IN.ABC123")
    message = only_message(wh.messages_body(item))
    assert message.phone is None
    assert message.wa_user_id == "IN.ABC123"


def test_bsuid_from_the_contact_when_the_message_has_none() -> None:
    body = wh.envelope(
        {"contacts": [wh.contact(wa_user_id="IN.XYZ")], "messages": [wh.message_item()]}
    )
    message = only_message(body)
    assert message.wa_user_id == "IN.XYZ" and message.display_name == "Test User"


def test_unknown_type_is_kept_as_unsupported() -> None:
    item = wh.message_item()
    item["type"] = "hologram"
    message = only_message(wh.messages_body(item))
    assert message.type == "unsupported" and not message.is_text_like


def test_one_bad_item_does_not_lose_the_others() -> None:
    good = wh.message_item(text="hello")
    no_id = {"timestamp": "1700000000", "type": "text", "from": "15551234567"}
    odd_shape = {**wh.message_item(), "text": "not an object"}
    parsed = parse_webhook(wh.messages_body(good, no_id, odd_shape))
    assert parsed is not None
    assert [m.wa_message_id for m in parsed.messages] == [good["id"], odd_shape["id"]]
    assert parsed.messages[1].type == "unsupported"
    assert parsed.skipped == 1


def test_message_without_any_sender_is_skipped() -> None:
    item = wh.message_item(phone=None)
    parsed = parse_webhook(wh.envelope({"messages": [item]}))
    assert parsed is not None and parsed.messages == [] and parsed.skipped == 1


@pytest.mark.parametrize("raw", [[], {"object": "page", "entry": []}, {"entry": 5}, "text"])
def test_not_a_whatsapp_webhook(raw: object) -> None:
    assert parse_webhook(raw) is None


def test_other_change_fields_are_ignored() -> None:
    body = wh.messages_body(wh.message_item())
    body["entry"][0]["changes"][0]["field"] = "account_update"
    parsed = parse_webhook(body)
    assert parsed is not None and parsed.messages == []


def test_status_with_our_reference() -> None:
    ref = OutboundRef(42, 2, "ab12cd34")
    body = wh.statuses_body(wh.status_item(message_id="wamid.OUT", ref=ref.encode()))
    parsed = parse_webhook(body)
    assert parsed is not None
    status = parsed.statuses[0]
    assert status.status == "delivered" and status.ref == ref and status.error_code is None


def test_failed_status_carries_the_error_code_without_text() -> None:
    item = wh.status_item(message_id="wamid.OUT", status="failed", error_code=131047)
    parsed = parse_webhook(wh.statuses_body(item))
    assert parsed is not None
    status = parsed.statuses[0]
    assert status.error_code == 131047
    assert status.error is not None and status.error["code"] == 131047


def test_other_status_values_are_ignored() -> None:
    parsed = parse_webhook(wh.statuses_body(wh.status_item(message_id="w", status="deleted")))
    assert parsed is not None and parsed.statuses == []


@pytest.mark.parametrize(
    "value", [None, "", "ob:1:2", "xx:1:2:n", "ob:a:2:n", "ob:1:b:n", "something else"]
)
def test_foreign_or_broken_references_decode_to_none(value: str | None) -> None:
    assert OutboundRef.decode(value) is None


def test_reference_round_trip() -> None:
    ref = OutboundRef(7, 1, "nonce")
    assert ref.encode() == "ob:7:1:nonce"
    assert OutboundRef.decode(ref.encode()) == ref
