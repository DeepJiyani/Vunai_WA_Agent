"""Meta WhatsApp Business Cloud API integration module using asynchronous HTTPX."""

from typing import Any

import httpx

from app.core.config import Settings
from app.core.constants import DEFAULT_HTTP_TIMEOUT, HEALTH_PROBE_TIMEOUT, META_GRAPH_BASE_URL
from app.core.exceptions import (
    AuthenticationError,
    ProviderNotConfiguredError,
    RateLimitExceededError,
    WhatsAppIntegrationError,
)
from app.core.logging import get_logger
from app.schemas.whatsapp import SendMessageResponse, WhatsAppWebhookPayload
from app.utils.helpers import sanitize_phone_number

logger = get_logger("integrations.whatsapp")


class WhatsAppClient:
    """Independent WhatsApp Business Cloud API client wrapping Meta Graph API."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._external_client = client

    def _get_headers(self) -> dict[str, str]:
        """Construct standard Meta Graph API authorization headers."""
        return {
            "Authorization": f"Bearer {self.settings.META_ACCESS_TOKEN}",
            "Content-Type": "application/json",
        }

    async def send_text_message(
        self,
        recipient: str,
        message: str,
        preview_url: bool = False,
    ) -> SendMessageResponse:
        """Send a standard text message to a WhatsApp user via Meta Cloud API.

        Args:
            recipient: Recipient phone number (E.164 digits).
            message: Text message content to transmit.
            preview_url: Whether to generate a link preview in the message.

        Returns:
            SendMessageResponse: Delivery response containing assigned wamid message ID.

        Raises:
            ProviderNotConfiguredError: If credentials or phone number ID are missing.
            AuthenticationError: On invalid Meta access token.
            RateLimitExceededError: On Meta rate limits.
            WhatsAppIntegrationError: On API rejection or network failure.
        """
        if not self.settings.is_whatsapp_configured:
            raise ProviderNotConfiguredError("whatsapp")

        clean_recipient = sanitize_phone_number(recipient)
        endpoint = self.settings.whatsapp_messages_endpoint
        logger.info(
            "Sending WhatsApp message to recipient ending in ...%s via %s",
            clean_recipient[-4:] if len(clean_recipient) >= 4 else clean_recipient,
            endpoint,
        )

        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": clean_recipient,
            "type": "text",
            "text": {
                "preview_url": preview_url,
                "body": message,
            },
        }

        try:
            async with (
                self._external_client
                if self._external_client
                else httpx.AsyncClient(timeout=DEFAULT_HTTP_TIMEOUT)
            ) as http_client:
                response = await http_client.post(
                    endpoint,
                    json=payload,
                    headers=self._get_headers(),
                )

            if response.status_code in (401, 403):
                logger.error("Meta WhatsApp authorization failed: %s", response.text)
                raise AuthenticationError(
                    "Invalid Meta Access Token or insufficient permissions.",
                    details=response.text,
                )

            if response.status_code == 429:
                logger.warning("WhatsApp API rate limit reached: %s", response.text)
                raise RateLimitExceededError("whatsapp", details=response.text)

            if response.is_error:
                error_body = response.text
                try:
                    error_json = response.json()
                    error_details = error_json.get("error", {})
                    error_msg = error_details.get("message", error_body)
                except Exception:
                    error_msg = error_body
                    error_details = None

                logger.error("Meta Graph API error (%s): %s", response.status_code, error_msg)
                raise WhatsAppIntegrationError(
                    f"Meta Graph API error ({response.status_code}): {error_msg}",
                    status_code=response.status_code,
                    details=error_details,
                )

            data = response.json()
            messages = data.get("messages", [])
            message_id = messages[0]["id"] if messages else "unknown_wamid"

            return SendMessageResponse(
                messaging_product=data.get("messaging_product", "whatsapp"),
                message_id=message_id,
                recipient=clean_recipient,
                status="accepted",
            )

        except (AuthenticationError, RateLimitExceededError, WhatsAppIntegrationError):
            raise

        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            logger.error("Network or timeout error communicating with Meta Graph API: %s", exc)
            raise WhatsAppIntegrationError(
                f"Network error communicating with Meta WhatsApp API: {exc}",
                status_code=504,
            ) from exc

        except Exception as exc:
            logger.exception("Unexpected error in WhatsApp message dispatch: %s", exc)
            raise WhatsAppIntegrationError(f"Unexpected error: {exc}", status_code=500) from exc

    def verify_webhook_handshake(self, mode: str, token: str, challenge: str) -> str:
        """Verify Meta Webhook subscription handshake parameters.

        Args:
            mode: hub.mode parameter (must be 'subscribe').
            token: hub.verify_token parameter.
            challenge: hub.challenge parameter.

        Returns:
            str: The challenge value to return in the HTTP response.

        Raises:
            AuthenticationError: If mode is not 'subscribe' or token does not match settings.
        """
        configured_token = self.settings.WHATSAPP_VERIFY_TOKEN
        if mode == "subscribe" and token and configured_token and token == configured_token:
            logger.info("Meta Webhook verification handshake succeeded.")
            return challenge

        logger.warning("Meta Webhook verification handshake failed. Invalid token or mode.")
        raise AuthenticationError("Webhook verification failed. Token or mode mismatch.")

    def parse_webhook_payload(self, raw_data: dict[str, Any]) -> WhatsAppWebhookPayload:
        """Validate and parse raw Meta webhook dictionary into Pydantic models."""
        return WhatsAppWebhookPayload.model_validate(raw_data)

    async def check_connection(self) -> bool:
        """Verify WhatsApp Phone Number ID and Access Token with a shallow Graph query."""
        if not self.settings.is_whatsapp_configured:
            return False

        version = self.settings.META_GRAPH_API_VERSION.strip("/")
        phone_id = self.settings.WHATSAPP_PHONE_NUMBER_ID.strip()
        endpoint = f"{META_GRAPH_BASE_URL}/{version}/{phone_id}?fields=id,verified_name"

        try:
            async with (
                self._external_client
                if self._external_client
                else httpx.AsyncClient(timeout=HEALTH_PROBE_TIMEOUT)
            ) as http_client:
                response = await http_client.get(endpoint, headers=self._get_headers())
                return response.status_code == 200
        except Exception as exc:
            logger.warning("WhatsApp connection check failed: %s", exc)
            return False
