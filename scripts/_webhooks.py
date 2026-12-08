"""Build and sign webhook bodies shaped like Meta's, for tests and simulate_webhook.

The shapes follow Meta's webhook reference for the Cloud API. Phone numbers and IDs
are test values.
"""

import itertools
import json
import time
from typing import Any

from app.core.security import generate_meta_signature

TEST_PHONE = "15551234567"
BUSINESS_PHONE_ID = "1234567890"
_counter = itertools.count(1)


def new_message_id() -> str:
    return f"wamid.SIM{int(time.time() * 1000)}{next(_counter):04d}"


def envelope(value: dict[str, Any]) -> dict[str, Any]:
    """Wrap a change value in the entry/changes envelope Meta posts."""
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "WABA_ID",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {
                                "display_phone_number": "15550000000",
                                "phone_number_id": BUSINESS_PHONE_ID,
                            },
                            **value,
                        },
                    }
                ],
            }
        ],
    }


def message_item(
    *,
    kind: str = "text",
    text: str = "Hi",
    phone: str | None = TEST_PHONE,
    wa_user_id: str | None = None,
    message_id: str | None = None,
    timestamp: int | None = None,
    reply_to: str | None = None,
) -> dict[str, Any]:
    """One message item. ``kind`` is a Meta message type; ``text`` fills its body."""
    item: dict[str, Any] = {
        "id": message_id or new_message_id(),
        "timestamp": str(timestamp if timestamp is not None else int(time.time())),
        "type": kind,
    }
    if phone is not None:
        item["from"] = phone
    if wa_user_id is not None:
        item["user_id"] = wa_user_id
    if reply_to:
        item["context"] = {"from": "15550000000", "id": reply_to}

    if kind == "text":
        item["text"] = {"body": text}
    elif kind == "interactive":
        item["interactive"] = {"type": "button_reply", "button_reply": {"id": "b1", "title": text}}
    elif kind == "list":
        item["type"] = "interactive"
        item["interactive"] = {
            "type": "list_reply",
            "list_reply": {"id": "r1", "title": text, "description": "row"},
        }
    elif kind == "button":
        item["button"] = {"text": text, "payload": "PAYLOAD_1"}
    elif kind in {"image", "video", "document"}:
        item[kind] = {"id": "MEDIA_1", "mime_type": "image/jpeg", "caption": text}
    elif kind in {"audio", "sticker"}:
        item[kind] = {"id": "MEDIA_1", "mime_type": "audio/ogg"}
    elif kind == "reaction":
        item["reaction"] = {"message_id": reply_to or "wamid.OUT", "emoji": "\U0001f44d"}
        item.pop("context", None)
    return item


def contact(phone: str | None = TEST_PHONE, wa_user_id: str | None = None) -> dict[str, Any]:
    entry: dict[str, Any] = {"profile": {"name": "Test User"}}
    if phone is not None:
        entry["wa_id"] = phone
    if wa_user_id is not None:
        entry["user_id"] = wa_user_id
    return entry


def messages_body(*items: dict[str, Any]) -> dict[str, Any]:
    """A webhook body carrying message items from one sender."""
    first = items[0]
    return envelope(
        {"contacts": [contact(first.get("from"), first.get("user_id"))], "messages": list(items)}
    )


def status_item(
    *,
    message_id: str,
    status: str = "delivered",
    phone: str = TEST_PHONE,
    ref: str | None = None,
    error_code: int | None = None,
    timestamp: int | None = None,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "id": message_id,
        "status": status,
        "timestamp": str(timestamp if timestamp is not None else int(time.time())),
        "recipient_id": phone,
    }
    if ref:
        item["biz_opaque_callback_data"] = ref
    if error_code is not None:
        item["errors"] = [
            {
                "code": error_code,
                "title": "Re-engagement message",
                "message": "Re-engagement message",
                "error_data": {"details": "More than 24 hours have passed"},
            }
        ]
    return item


def statuses_body(*items: dict[str, Any]) -> dict[str, Any]:
    return envelope({"statuses": list(items)})


def encode(body: dict[str, Any]) -> bytes:
    return json.dumps(body, ensure_ascii=False).encode("utf-8")


def signed_headers(body: bytes, app_secret: str) -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "X-Hub-Signature-256": generate_meta_signature(body, app_secret),
    }
