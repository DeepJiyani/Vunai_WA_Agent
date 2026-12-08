"""WhatsApp Cloud API endpoints for message dispatch and webhook handling."""

import hashlib
import json
from typing import Any

from fastapi import APIRouter, Body, Depends, Header, Query, Request, Response
from pydantic import ValidationError

from app.api.dependencies import get_app_settings, get_whatsapp_service, require_admin
from app.core.config import Settings
from app.core.constants import META_SIGNATURE_HEADER
from app.core.exceptions import SignatureVerificationError
from app.core.logging import get_logger
from app.core.security import verify_meta_signature
from app.schemas.common import StandardResponse
from app.schemas.whatsapp import (
    SendMessageResponse,
    SendTextMessageRequest,
    WhatsAppWebhookPayload,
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


WHATSAPP_OBJECT = "whatsapp_business_account"


def _ignored(reason: str, body: bytes) -> StandardResponse[dict[str, Any]]:
    """Answer 200 so Meta does not retry a body we can never use; log only its size and hash."""
    digest = hashlib.sha256(body).hexdigest()[:12]
    logger.warning("Ignored webhook body (%s): %d bytes, sha256 %s", reason, len(body), digest)
    return StandardResponse(success=True, data={"status": "ignored", "reason": reason})


def _log_event(event: WhatsAppWebhookPayload) -> None:
    """Log what arrived without logging what anyone wrote."""
    for entry in event.entry:
        for change in entry.changes:
            for message in change.value.messages or []:
                logger.info(
                    "WhatsApp message received: id=%s type=%s from=...%s",
                    message.id,
                    message.type,
                    message.from_[-4:],
                )
            for item in change.value.statuses or []:
                logger.info("WhatsApp status update: id=%s status=%s", item.id, item.status)


@router.post(
    "/webhook",
    response_model=StandardResponse[dict[str, Any]],
    summary="Receive WhatsApp Webhook Event",
    description=(
        "Verifies the X-Hub-Signature-256 header, then parses the event. A signed body that "
        "cannot be used is answered with 200 and ignored, so Meta does not retry it."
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
    """Verify, parse and log an incoming event. Saving and replying come in Phase 1."""
    body = await request.body()

    # Always checked; with no app secret configured nothing verifies.
    if not verify_meta_signature(body, x_hub_signature_256, settings.WHATSAPP_APP_SECRET):
        logger.warning("Rejected webhook event: missing or invalid X-Hub-Signature-256.")
        raise SignatureVerificationError("Invalid or missing X-Hub-Signature-256 header.")

    try:
        raw: Any = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _ignored("not JSON", body)

    try:
        event = WhatsAppWebhookPayload.model_validate(raw)
    except ValidationError:
        return _ignored("unexpected shape", body)
    if event.object != WHATSAPP_OBJECT:
        return _ignored(f"object '{event.object[:40]}'", body)

    _log_event(event)
    return StandardResponse(
        success=True,
        data={"status": "received", "object": event.object, "entry_count": len(event.entry)},
    )
