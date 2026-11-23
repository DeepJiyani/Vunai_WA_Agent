"""Application service managing WhatsApp Cloud API operations and webhook routing."""

from typing import Any

from app.core.config import Settings
from app.core.logging import get_logger
from app.integrations.whatsapp_client import WhatsAppClient
from app.schemas.whatsapp import SendMessageResponse, WhatsAppWebhookPayload

logger = get_logger("services.whatsapp")


class WhatsAppService:
    """Service orchestrating WhatsApp message delivery and webhook verification."""

    def __init__(
        self,
        settings: Settings,
        client: WhatsAppClient | None = None,
    ) -> None:
        self.settings = settings
        self.client = client or WhatsAppClient(settings)

    async def send_text_message(
        self,
        recipient: str,
        message: str,
        preview_url: bool = False,
    ) -> SendMessageResponse:
        """Send a standard text message through WhatsApp Cloud API."""
        return await self.client.send_text_message(
            recipient=recipient,
            message=message,
            preview_url=preview_url,
        )

    def verify_webhook(self, mode: str, token: str, challenge: str) -> str:
        """Verify Meta Webhook subscription handshake."""
        return self.client.verify_webhook_handshake(mode=mode, token=token, challenge=challenge)

    def parse_webhook_event(self, raw_data: dict[str, Any]) -> WhatsAppWebhookPayload:
        """Parse and validate incoming Meta webhook event payload."""
        return self.client.parse_webhook_payload(raw_data)

    async def check_connection(self) -> bool:
        """Verify WhatsApp Cloud API credentials and reachability."""
        return await self.client.check_connection()
