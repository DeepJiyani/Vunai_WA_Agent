"""Application service managing WhatsApp Cloud API operations and webhook routing."""

from app.core.config import Settings
from app.core.logging import get_logger
from app.integrations.whatsapp_client import WhatsAppClient

logger = get_logger("services.whatsapp")


class WhatsAppService:
    """Webhook verification and the connection check. Sending goes through the worker."""

    def __init__(self, settings: Settings, client: WhatsAppClient) -> None:
        self.settings = settings
        self.client = client

    def verify_webhook(self, mode: str, token: str, challenge: str) -> str:
        """Verify Meta Webhook subscription handshake."""
        return self.client.verify_webhook_handshake(mode=mode, token=token, challenge=challenge)

    async def check_connection(self) -> bool:
        """Verify WhatsApp Cloud API credentials and reachability."""
        return await self.client.check_connection()
