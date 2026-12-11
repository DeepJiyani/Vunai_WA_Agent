"""Meta WhatsApp Business Cloud API integration module using asynchronous HTTPX."""

import sys
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.config import Settings
from app.core.constants import HEALTH_PROBE_TIMEOUT
from app.core.exceptions import (
    AuthenticationError,
)
from app.core.logging import get_logger
from app.messaging.content import MAX_BODY, Button, ListMenu, Template

logger = get_logger("integrations.whatsapp")

MARK_READ_TIMEOUT = 10.0
# Meta error codes that mean "slow down": the message was not sent and may be retried.
# 4 and 80007: app and account rate limits; 130429: throughput; 131048: spam rate
# limit; 131056: too many messages to this one number in a short time.
RATE_LIMIT_CODES = frozenset({4, 80007, 130429, 131048, 131056})


@dataclass(frozen=True)
class Accepted:
    """Meta took the message. Its ID can be missing; a status update brings it later."""

    wa_message_id: str | None


@dataclass(frozen=True)
class NotSent:
    """The message certainly did not go out (no connection, rate limit): try again later."""

    reason: str


@dataclass(frozen=True)
class Rejected:
    """Meta refused the message; sending the same thing again will not help."""

    code: int | None
    detail: dict[str, Any]


@dataclass(frozen=True)
class Doubtful:
    """No clear answer (timeout after sending, 5xx): the message may or may not be out."""

    reason: str


SendOutcome = Accepted | NotSent | Rejected | Doubtful


def _meta_error(response: httpx.Response) -> tuple[int | None, dict[str, Any]]:
    """Meta's error code and a small record of the error (no message text)."""
    try:
        error = response.json().get("error", {})
    except ValueError:
        error = {}
    if not isinstance(error, dict):
        error = {}
    code = error.get("code") if isinstance(error.get("code"), int) else None
    detail = {
        "http_status": response.status_code,
        "code": code,
        "message": str(error.get("message", ""))[:300],
        "fbtrace_id": error.get("fbtrace_id"),
    }
    return code, detail


def _print_dry_run(to: str, body: str) -> None:
    """Show a dry-run reply in the terminal only (never in the logs)."""
    line = f"[dry run] to ...{to[-4:]}: {body}\n"
    encoding = sys.stdout.encoding or "utf-8"
    sys.stdout.write(line.encode(encoding, errors="replace").decode(encoding))
    sys.stdout.flush()


class WhatsAppClient:
    """Independent WhatsApp Business Cloud API client wrapping Meta Graph API."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient) -> None:
        """``client`` is shared for the life of the process; this class never closes it."""
        self.settings = settings
        self._http = client

    def _get_headers(self) -> dict[str, str]:
        """Construct standard Meta Graph API authorization headers."""
        return {
            "Authorization": f"Bearer {self.settings.META_ACCESS_TOKEN}",
            "Content-Type": "application/json",
        }

    async def send_text(self, to: str, body: str, *, ref: str | None = None) -> SendOutcome:
        """Send one text message and say what is known about it afterwards.

        Never raises for a failed send: the outcome tells the caller whether the
        message is out, is certainly not out, was refused, or is in doubt.

        Args:
            to: Recipient phone number, digits with country code.
            ref: Our reference for this attempt. Meta returns it with every status
                update as ``biz_opaque_callback_data``.
        """
        message = {"type": "text", "text": {"preview_url": False, "body": body}}
        return await self._send(to, message, ref=ref, shown=body)

    async def send_buttons(
        self, to: str, body: str, buttons: Sequence[Button], *, ref: str | None = None
    ) -> SendOutcome:
        """Send a text with up to three reply buttons (only inside the 24-hour window).
        A press comes back as an ``interactive`` message with the button's ID."""
        message = {
            "type": "interactive",
            "interactive": {
                "type": "button",
                "body": {"text": body[:MAX_BODY]},
                "action": {
                    "buttons": [
                        {"type": "reply", "reply": {"id": b.id, "title": b.title}} for b in buttons
                    ]
                },
            },
        }
        titles = " | ".join(b.title for b in buttons)
        return await self._send(to, message, ref=ref, shown=f"{body}  [{titles}]")

    async def send_list(
        self, to: str, body: str, menu: ListMenu, *, ref: str | None = None
    ) -> SendOutcome:
        """Send a text with a list of up to ten choices (only inside the 24-hour window).
        A choice comes back as an ``interactive`` message with the row's ID."""
        message = {
            "type": "interactive",
            "interactive": {
                "type": "list",
                "body": {"text": body[:MAX_BODY]},
                "action": {
                    "button": menu.button,
                    "sections": [
                        {
                            "title": menu.button,
                            "rows": [
                                {"id": r.id, "title": r.title, "description": r.description}
                                if r.description
                                else {"id": r.id, "title": r.title}
                                for r in menu.rows
                            ],
                        }
                    ],
                },
            },
        }
        titles = " | ".join(r.title for r in menu.rows)
        return await self._send(to, message, ref=ref, shown=f"{body}  [{menu.button}: {titles}]")

    async def send_template(
        self, to: str, template: Template, *, ref: str | None = None
    ) -> SendOutcome:
        """Send an approved template (the only kind allowed outside the window). A tap
        on one of its quick replies comes back as a ``button`` message with the payload."""
        components: list[dict[str, Any]] = []
        if template.params:
            parameters = [{"type": "text", "text": p} for p in template.params]
            components.append({"type": "body", "parameters": parameters})
        for index, payload in enumerate(template.quick_replies):
            components.append(
                {
                    "type": "button",
                    "sub_type": "quick_reply",
                    "index": str(index),
                    "parameters": [{"type": "payload", "payload": payload}],
                }
            )
        message = {
            "type": "template",
            "template": {
                "name": template.name,
                "language": {"code": template.language},
                "components": components,
            },
        }
        shown = f"template {template.name}/{template.language}: {' | '.join(template.params)}"
        return await self._send(to, message, ref=ref, shown=shown)

    async def _send(
        self, to: str, message: dict[str, Any], *, ref: str | None, shown: str
    ) -> SendOutcome:
        """Post one message; ``shown`` is what a dry run prints instead."""
        if self.settings.WHATSAPP_DRY_RUN:
            _print_dry_run(to, shown)
            return Accepted(f"dry:{ref or uuid.uuid4().hex}")
        if not self.settings.is_whatsapp_configured:
            return NotSent("WhatsApp is not configured")

        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to,
            **message,
        }
        if ref:
            payload["biz_opaque_callback_data"] = ref
        try:
            response = await self._http.post(
                self.settings.whatsapp_messages_endpoint, json=payload, headers=self._get_headers()
            )
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            return NotSent(f"could not connect ({type(exc).__name__})")
        except httpx.HTTPError as exc:  # the request may have reached Meta
            return Doubtful(f"no answer ({type(exc).__name__})")
        return self._send_outcome(response)

    @staticmethod
    def _send_outcome(response: httpx.Response) -> SendOutcome:
        if response.is_success:
            try:
                wa_message_id = response.json()["messages"][0]["id"]
            except (ValueError, LookupError, TypeError):
                wa_message_id = None
            return Accepted(wa_message_id if isinstance(wa_message_id, str) else None)

        status = response.status_code
        code, detail = _meta_error(response)
        if status == 429 or code in RATE_LIMIT_CODES:
            return NotSent(f"rate limited (HTTP {status}, code {code})")
        if status in (401, 403):
            logger.error("Meta refused our access token (HTTP %s, code %s)", status, code)
            return NotSent(f"not authorised (HTTP {status}, code {code})")
        if status >= 500:
            return Doubtful(f"HTTP {status}")
        return Rejected(code, detail)

    async def mark_read(self, wa_message_id: str, *, typing: bool = True) -> bool:
        """Mark a user's message as read and, with ``typing``, show "typing…".

        Best effort: a failure is logged and reported as False, never raised.
        """
        if self.settings.WHATSAPP_DRY_RUN or not self.settings.is_whatsapp_configured:
            return False
        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "status": "read",
            "message_id": wa_message_id,
        }
        if typing:
            payload["typing_indicator"] = {"type": "text"}
        try:
            response = await self._http.post(
                self.settings.whatsapp_messages_endpoint,
                json=payload,
                headers=self._get_headers(),
                timeout=MARK_READ_TIMEOUT,
            )
        except httpx.HTTPError as exc:
            logger.warning("Could not mark %s as read (%s)", wa_message_id, type(exc).__name__)
            return False
        if response.is_error:
            code, _ = _meta_error(response)
            logger.warning(
                "Could not mark %s as read (HTTP %s, code %s)",
                wa_message_id,
                response.status_code,
                code,
            )
            return False
        return True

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

    async def check_connection(self) -> bool:
        """Verify WhatsApp Phone Number ID and Access Token with a shallow Graph query."""
        if not self.settings.is_whatsapp_configured:
            return False

        version = self.settings.META_GRAPH_API_VERSION.strip("/")
        phone_id = self.settings.WHATSAPP_PHONE_NUMBER_ID.strip()
        base = self.settings.META_GRAPH_BASE_URL.rstrip("/")
        endpoint = f"{base}/{version}/{phone_id}?fields=id,verified_name"

        try:
            response = await self._http.get(
                endpoint, headers=self._get_headers(), timeout=HEALTH_PROBE_TIMEOUT
            )
            return response.status_code == 200
        except Exception as exc:
            logger.warning("WhatsApp connection check failed: %s", exc)
            return False
