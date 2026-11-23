"""Pydantic schemas for WhatsApp Cloud API requests, responses, and webhook payloads."""

from typing import Any

from pydantic import BaseModel, Field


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


# Webhook Ingestion Schemas
class WhatsAppTextMessage(BaseModel):
    """WhatsApp text message body structure."""

    body: str


class WhatsAppMessage(BaseModel):
    """Incoming WhatsApp message item within a webhook change value."""

    from_: str = Field(alias="from", description="Sender phone number")
    id: str = Field(description="Unique message identifier")
    timestamp: str = Field(description="Unix timestamp string when message was sent")
    type: str = Field(description="Message type (e.g., text, image, audio, interactive)")
    text: WhatsAppTextMessage | None = Field(
        default=None, description="Present when type is 'text'"
    )

    model_config = {"populate_by_name": True}


class WhatsAppContact(BaseModel):
    """Sender profile contact details."""

    profile: dict[str, str] = Field(default_factory=dict)
    wa_id: str = Field(description="Sender WhatsApp user ID (phone number)")


class WhatsAppStatusItem(BaseModel):
    """Message delivery status update item (sent, delivered, read, failed)."""

    id: str
    status: str
    timestamp: str
    recipient_id: str
    errors: list[dict[str, Any]] | None = None


class WhatsAppChangeValue(BaseModel):
    """Value payload inside a Meta webhook change object."""

    messaging_product: str = Field(default="whatsapp")
    metadata: dict[str, Any] = Field(default_factory=dict)
    contacts: list[WhatsAppContact] | None = None
    messages: list[WhatsAppMessage] | None = None
    statuses: list[WhatsAppStatusItem] | None = None


class WhatsAppChange(BaseModel):
    """Individual change notification in a webhook entry."""

    field: str
    value: WhatsAppChangeValue


class WhatsAppEntry(BaseModel):
    """Webhook entry representing updates for a WhatsApp Business Account."""

    id: str = Field(description="WhatsApp Business Account ID")
    changes: list[WhatsAppChange] = Field(default_factory=list)


class WhatsAppWebhookPayload(BaseModel):
    """Complete incoming webhook payload structure sent by Meta."""

    object: str = Field(description="Expected to be 'whatsapp_business_account'")
    entry: list[WhatsAppEntry] = Field(default_factory=list)
