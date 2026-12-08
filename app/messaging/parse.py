"""Turn a webhook body from Meta into incoming messages and status updates.

Each item is checked on its own: an item in an unexpected shape is logged (type and
ID only, never what anyone wrote) and skipped, and the other items are still used. A
message whose type we do not know is kept as ``unsupported`` so the user still gets
an answer.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from app.core.logging import get_logger
from app.schemas.whatsapp import (
    WebhookContact,
    WebhookEnvelope,
    WebhookMessage,
    WebhookStatus,
)

logger = get_logger("messaging.parse")

WHATSAPP_OBJECT = "whatsapp_business_account"

# Answered by the model, with ``text`` as what the user said.
TEXT_LIKE_TYPES = frozenset({"text", "interactive", "button"})
# The bot cannot read these yet; a turn with only these gets the "text only" message.
MEDIA_TYPES = frozenset(
    {"image", "audio", "video", "document", "sticker", "location", "contacts", "unsupported"}
)
# Never answered.
SILENT_TYPES = frozenset({"reaction", "system", "request_welcome"})

KNOWN_TYPES = TEXT_LIKE_TYPES | MEDIA_TYPES | SILENT_TYPES
STATUS_VALUES = frozenset({"sent", "delivered", "read", "failed"})
OUTBOUND_REF_PREFIX = "ob"


@dataclass(frozen=True)
class InboundMessage:
    wa_message_id: str
    phone: str | None  # digits with country code; None for a username-only user
    wa_user_id: str | None  # business-scoped user ID (BSUID)
    display_name: str | None
    sent_at: datetime
    type: str
    text: str | None  # the text, a button title, or a media caption
    reply_to_wa_id: str | None
    details: dict[str, Any] = field(default_factory=dict)  # type-specific, e.g. button id

    @property
    def is_text_like(self) -> bool:
        return self.type in TEXT_LIKE_TYPES and bool(self.text)


@dataclass(frozen=True)
class OutboundRef:
    """Our reference on a send, returned by Meta as biz_opaque_callback_data."""

    outbound_id: int
    attempt: int
    nonce: str

    def encode(self) -> str:
        return f"{OUTBOUND_REF_PREFIX}:{self.outbound_id}:{self.attempt}:{self.nonce}"

    @classmethod
    def decode(cls, value: str | None) -> "OutboundRef | None":
        parts = (value or "").split(":")
        if len(parts) != 4 or parts[0] != OUTBOUND_REF_PREFIX:
            return None
        try:
            return cls(int(parts[1]), int(parts[2]), parts[3])
        except ValueError:
            return None


@dataclass(frozen=True)
class StatusUpdate:
    wa_message_id: str
    status: str  # sent, delivered, read or failed
    timestamp: datetime
    ref: OutboundRef | None
    error_code: int | None = None
    error: dict[str, Any] | None = None  # code, title, details; never message text


@dataclass(frozen=True)
class ParsedWebhook:
    messages: list[InboundMessage]
    statuses: list[StatusUpdate]
    skipped: int = 0


def parse_webhook(raw: Any) -> ParsedWebhook | None:
    """Return the usable items, or None if the body is not a WhatsApp webhook at all."""
    try:
        envelope = WebhookEnvelope.model_validate(raw)
    except ValidationError:
        return None
    if envelope.object != WHATSAPP_OBJECT:
        return None

    messages: list[InboundMessage] = []
    statuses: list[StatusUpdate] = []
    skipped = 0
    for entry in envelope.entry:
        for change in entry.changes:
            if change.field != "messages":
                continue
            value = change.value
            for error in value.errors:
                logger.warning("Webhook error from Meta: code=%s", error.get("code"))
            contacts = _contacts(value.contacts)
            for item in value.messages:
                message = _message(item, contacts)
                if message is None:
                    skipped += 1
                else:
                    messages.append(message)
            for item in value.statuses:
                status = _status(item)
                if status is None:
                    skipped += 1
                else:
                    statuses.append(status)
    return ParsedWebhook(messages, statuses, skipped)


def _contacts(items: list[dict[str, Any]]) -> list[WebhookContact]:
    contacts = []
    for item in items:
        try:
            contacts.append(WebhookContact.model_validate(item))
        except ValidationError:
            logger.warning("Skipped a webhook contact in an unexpected shape")
    return contacts


def _contact_for(message: WebhookMessage, contacts: list[WebhookContact]) -> WebhookContact | None:
    for contact in contacts:
        if (message.from_ and contact.wa_id == message.from_) or (
            message.user_id and contact.user_id == message.user_id
        ):
            return contact
    return contacts[0] if len(contacts) == 1 else None


def _message(item: dict[str, Any], contacts: list[WebhookContact]) -> InboundMessage | None:
    try:
        message = WebhookMessage.model_validate(item)
    except ValidationError:
        return _unsupported(item)

    contact = _contact_for(message, contacts)
    phone = _digits(message.from_ or (contact.wa_id if contact else None))
    wa_user_id = message.user_id or (contact.user_id if contact else None)
    if not phone and not wa_user_id:
        logger.warning("Skipped message %s: no sender identifier", message.id)
        return None
    name = contact.profile.get("name") if contact else None

    kind, text, details = _content(message)
    return InboundMessage(
        wa_message_id=message.id,
        phone=phone,
        wa_user_id=wa_user_id,
        display_name=name if isinstance(name, str) else None,
        sent_at=datetime.fromtimestamp(message.timestamp, UTC),
        type=kind,
        text=text,
        reply_to_wa_id=message.context.id if message.context else None,
        details=details,
    )


def _content(message: WebhookMessage) -> tuple[str, str | None, dict[str, Any]]:
    """The normalised type, what the user said, and type details."""
    kind = message.type if message.type in KNOWN_TYPES else "unsupported"

    if kind == "text" and message.text:
        return kind, message.text.body, {}
    if kind == "interactive" and message.interactive:
        reply = message.interactive.get(str(message.interactive.get("type")), {})
        if isinstance(reply, dict) and reply.get("title"):
            details = {"reply_id": reply.get("id"), "reply_type": message.interactive.get("type")}
            return kind, str(reply["title"]), details
        return "unsupported", None, {}
    if kind == "button" and message.button:
        return kind, message.button.text, {"payload": message.button.payload}
    if kind == "reaction" and message.reaction:
        details = {"emoji": message.reaction.emoji, "message_id": message.reaction.message_id}
        return kind, None, details
    media = getattr(message, kind, None) if kind in MEDIA_TYPES else None
    if media is not None:
        return kind, media.caption, {"media_id": media.id, "mime_type": media.mime_type}
    if kind == "system":
        return kind, None, {"system_type": (message.system or {}).get("type")}
    if kind in TEXT_LIKE_TYPES:  # declared text-like but the body is missing
        return "unsupported", None, {}
    return kind, None, {}


def _unsupported(item: dict[str, Any]) -> InboundMessage | None:
    """Keep a message we cannot validate, if it has enough to be answered."""
    message_id = item.get("id")
    sender = _digits(item.get("from"))
    wa_user_id = item.get("user_id")
    try:
        sent_at = datetime.fromtimestamp(int(item.get("timestamp", "")), UTC)
    except (TypeError, ValueError):
        sent_at = None
    if not isinstance(message_id, str) or sent_at is None or not (sender or wa_user_id):
        logger.warning("Skipped a webhook message in an unexpected shape: id=%s", message_id)
        return None
    logger.warning("Message %s kept as unsupported: unexpected shape", message_id)
    return InboundMessage(
        wa_message_id=message_id,
        phone=sender,
        wa_user_id=wa_user_id if isinstance(wa_user_id, str) else None,
        display_name=None,
        sent_at=sent_at,
        type="unsupported",
        text=None,
        reply_to_wa_id=None,
    )


def _status(item: dict[str, Any]) -> StatusUpdate | None:
    try:
        status = WebhookStatus.model_validate(item)
    except ValidationError:
        logger.warning("Skipped a status update in an unexpected shape: id=%s", item.get("id"))
        return None
    if status.status not in STATUS_VALUES:
        return None  # e.g. 'deleted' or 'warning': nothing to reconcile
    first_error = status.errors[0] if status.errors else None
    error = None
    if first_error is not None:
        details = (first_error.error_data or {}).get("details")
        error = {"code": first_error.code, "title": first_error.title, "details": details}
    return StatusUpdate(
        wa_message_id=status.id,
        status=status.status,
        timestamp=datetime.fromtimestamp(status.timestamp, UTC),
        ref=OutboundRef.decode(status.biz_opaque_callback_data),
        error_code=first_error.code if first_error else None,
        error=error,
    )


def _digits(value: str | None) -> str | None:
    digits = "".join(ch for ch in value or "" if ch.isdigit())
    return digits or None
