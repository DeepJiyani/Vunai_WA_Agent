"""Pydantic schemas for WhatsApp Cloud API requests, responses, and webhook payloads."""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class SendTextMessageRequest(BaseModel):
    """Request payload to send a text message via WhatsApp Cloud API."""

    recipient: str = Field(
        ...,
        min_length=5,
        max_length=20,
        description="Recipient phone number in E.164 format (with or without leading '+').",
        examples=["15551234567"],
    )
    message: str = Field(
        ...,
        min_length=1,
        max_length=4096,
        description="The text message body to deliver to the recipient.",
        examples=["Hello from WhatsApp Cloud API Backend!"],
    )
    preview_url: bool = Field(
        default=False,
        description="Whether to generate a link preview if URL is detected in text.",
    )


class SendMessageResponse(BaseModel):
    """Response payload returned when a WhatsApp message is accepted by Meta."""

    messaging_product: str = Field(default="whatsapp")
    message_id: str = Field(
        description="Unique WhatsApp message ID assigned by Meta (e.g. wamid.HBg...)"
    )
    recipient: str = Field(description="Normalized recipient phone number")
    status: str = Field(default="accepted", description="Delivery dispatch status")


# Webhook schemas.
#
# The envelope keeps each message, contact and status as a raw dict, so that one item
# Meta sends in an unexpected shape cannot make us drop the others: app.messaging.parse
# validates every item on its own with the item models below. Fields Meta may leave
# out are optional; in particular a user with a WhatsApp username can arrive with only
# a business-scoped user ID (user_id) and no phone number (from / wa_id).


class WebhookChangeValue(BaseModel):
    messaging_product: str = "whatsapp"
    metadata: dict[str, Any] = Field(default_factory=dict)
    contacts: list[dict[str, Any]] = Field(default_factory=list)
    messages: list[dict[str, Any]] = Field(default_factory=list)
    statuses: list[dict[str, Any]] = Field(default_factory=list)
    errors: list[dict[str, Any]] = Field(default_factory=list)


class WebhookChange(BaseModel):
    field: str
    value: WebhookChangeValue


class WebhookEntry(BaseModel):
    id: str = ""
    changes: list[WebhookChange] = Field(default_factory=list)


class WebhookEnvelope(BaseModel):
    object: str
    entry: list[WebhookEntry] = Field(default_factory=list)


class WebhookContact(BaseModel):
    model_config = ConfigDict(extra="ignore")

    profile: dict[str, Any] = Field(default_factory=dict)
    wa_id: str | None = None
    user_id: str | None = None


class TextBody(BaseModel):
    body: str


class MessageContext(BaseModel):
    """Present when the user quotes (replies to) an earlier message."""

    id: str | None = None
    from_: str | None = Field(default=None, alias="from")


class ButtonTap(BaseModel):
    """A tap on a template's quick-reply button."""

    text: str = ""
    payload: str | None = None


class Reaction(BaseModel):
    message_id: str | None = None
    emoji: str | None = None  # empty or missing when a reaction is removed


class Media(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str | None = None
    mime_type: str | None = None
    caption: str | None = None


class WebhookMessage(BaseModel):
    """One incoming message item."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    id: str
    timestamp: int
    type: str
    from_: str | None = Field(default=None, alias="from")
    user_id: str | None = None
    parent_user_id: str | None = None
    context: MessageContext | None = None
    text: TextBody | None = None
    interactive: dict[str, Any] | None = None
    button: ButtonTap | None = None
    reaction: Reaction | None = None
    image: Media | None = None
    audio: Media | None = None
    video: Media | None = None
    document: Media | None = None
    sticker: Media | None = None
    system: dict[str, Any] | None = None


class StatusError(BaseModel):
    model_config = ConfigDict(extra="ignore")

    code: int
    title: str | None = None
    message: str | None = None
    error_data: dict[str, Any] | None = None


class WebhookStatus(BaseModel):
    """One delivery status update for a message we sent."""

    model_config = ConfigDict(extra="ignore")

    id: str
    status: str
    timestamp: int
    recipient_id: str | None = None
    recipient_user_id: str | None = None
    biz_opaque_callback_data: str | None = None
    errors: list[StatusError] = Field(default_factory=list)
