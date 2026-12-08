"""WhatsApp Cloud API endpoints for message dispatch and webhook handling."""

import hashlib
import json
from typing import Any

import asyncpg
from fastapi import APIRouter, Body, Depends, Header, Query, Request, Response

from app.api.dependencies import (
    get_app_settings,
    get_pool,
    get_whatsapp_service,
    require_admin,
)
from app.core.config import Settings
from app.core.constants import META_SIGNATURE_HEADER
from app.core.exceptions import DatabaseUnavailableError, SignatureVerificationError
from app.core.logging import get_logger
from app.core.security import verify_meta_signature
from app.messaging.inbound import save_message, save_status
from app.messaging.parse import ParsedWebhook, parse_webhook
from app.schemas.common import StandardResponse
from app.schemas.whatsapp import (
    SendMessageResponse,
    SendTextMessageRequest,
)
from app.services.whatsapp_service import WhatsAppService

logger = get_logger("api.v1.whatsapp")
router = APIRouter(prefix="/whatsapp", tags=["WhatsApp Cloud API"])


@router.post(
    "/messages/text",
    response_model=StandardResponse[SendMessageResponse],
    summary="Send WhatsApp Text Message",
    description=(
        "Transmits an outbound text message to a WhatsApp user via Meta Cloud API. "
        "Admin only: needs the X-Admin-Key header."
    ),
    dependencies=[Depends(require_admin)],
)
async def send_text_message_endpoint(
    request: SendTextMessageRequest = Body(...),
    whatsapp_service: WhatsAppService = Depends(get_whatsapp_service),
) -> StandardResponse[SendMessageResponse]:
    """Dispatch an outbound text message through WhatsApp Cloud API."""
    result = await whatsapp_service.send_text_message(
        recipient=request.recipient,
        message=request.message,
        preview_url=request.preview_url,
    )
    return StandardResponse(success=True, data=result)


@router.get(
    "/webhook",
    summary="Meta Webhook Verification Handshake",
    description=(
        "Handles the GET subscription handshake challenge sent by Meta when configuring "
        "a WhatsApp Webhook endpoint."
    ),
    response_class=Response,
)
async def webhook_verification_handshake(
    hub_mode: str = Query(..., alias="hub.mode", description="Subscription mode ('subscribe')"),
    hub_verify_token: str = Query(
        ..., alias="hub.verify_token", description="Custom verification secret token"
    ),
    hub_challenge: str = Query(
        ..., alias="hub.challenge", description="Challenge string to return to Meta"
    ),
    whatsapp_service: WhatsAppService = Depends(get_whatsapp_service),
) -> Response:
    """Validate webhook handshake parameters and return plain-text challenge string to Meta."""
    challenge = whatsapp_service.verify_webhook(
        mode=hub_mode,
        token=hub_verify_token,
        challenge=hub_challenge,
    )
    return Response(content=challenge, media_type="text/plain", status_code=200)


def _ignored(reason: str, body: bytes) -> StandardResponse[dict[str, Any]]:
    """Answer 200 so Meta does not retry a body we can never use; log only its size and hash."""
    digest = hashlib.sha256(body).hexdigest()[:12]
    logger.warning("Ignored webhook body (%s): %d bytes, sha256 %s", reason, len(body), digest)
    return StandardResponse(success=True, data={"status": "ignored", "reason": reason})


def _log_event(event: ParsedWebhook) -> None:
    """Log what arrived without logging what anyone wrote."""
    for message in event.messages:
        sender = message.phone or message.wa_user_id or ""
        logger.info(
            "WhatsApp message received: id=%s type=%s from=...%s",
            message.wa_message_id,
            message.type,
            sender[-4:],
        )
    for status in event.statuses:
        logger.info("WhatsApp status update: id=%s status=%s", status.wa_message_id, status.status)


# Errors that mean "the database cannot take this right now": answer 503 so Meta
# sends the event again later. Items saved before the error are duplicates then.
_DATABASE_ERRORS = (asyncpg.PostgresError, asyncpg.InterfaceError, OSError)  # incl. TimeoutError


@router.post(
    "/webhook",
    response_model=StandardResponse[dict[str, Any]],
    summary="Receive WhatsApp Webhook Event",
    description=(
        "Verifies the X-Hub-Signature-256 header, then saves each message and status in "
        "its own transaction. A signed body that cannot be used is answered with 200 and "
        "ignored; if the database cannot save, the answer is 503 so Meta retries."
    ),
)
async def receive_webhook_event(
    request: Request,
    x_hub_signature_256: str | None = Header(
        default=None,
        alias=META_SIGNATURE_HEADER,
        description="HMAC-SHA256 signature calculated with Meta App Secret",
    ),
    settings: Settings = Depends(get_app_settings),
) -> StandardResponse[dict[str, Any]]:
    """Verify and save an incoming event. Replies are the worker's job (rule 2)."""
    body = await request.body()

    # Always checked; with no app secret configured nothing verifies.
    if not verify_meta_signature(body, x_hub_signature_256, settings.WHATSAPP_APP_SECRET):
        logger.warning("Rejected webhook event: missing or invalid X-Hub-Signature-256.")
        raise SignatureVerificationError("Invalid or missing X-Hub-Signature-256 header.")

    try:
        raw: Any = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _ignored("not JSON", body)

    event = parse_webhook(raw)
    if event is None:
        return _ignored("not a WhatsApp webhook", body)

    _log_event(event)
    pool = get_pool(request)
    saved = 0
    try:
        for message in event.messages:
            result = await save_message(pool, message)
            saved += result.outcome == "saved"
        for status in event.statuses:
            await save_status(pool, status)
    except _DATABASE_ERRORS as exc:
        logger.error("Could not save webhook event (%s); answering 503", type(exc).__name__)
        raise DatabaseUnavailableError() from exc

    return StandardResponse(
        success=True,
        data={
            "status": "received",
            "messages": len(event.messages),
            "saved": saved,
            "statuses": len(event.statuses),
        },
    )
