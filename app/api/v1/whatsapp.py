"""WhatsApp Cloud API endpoints for message dispatch and webhook handling."""

from typing import Any

from fastapi import APIRouter, Body, Depends, Header, Query, Request, Response

from app.api.dependencies import get_app_settings, get_whatsapp_service
from app.core.config import Settings
from app.core.constants import META_SIGNATURE_HEADER
from app.core.exceptions import SignatureVerificationError
from app.core.logging import get_logger
from app.core.security import verify_meta_signature
from app.schemas.common import StandardResponse
from app.schemas.whatsapp import SendMessageResponse, SendTextMessageRequest
from app.services.whatsapp_service import WhatsAppService

logger = get_logger("api.v1.whatsapp")
router = APIRouter(prefix="/whatsapp", tags=["WhatsApp Cloud API"])


@router.post(
    "/messages/text",
    response_model=StandardResponse[SendMessageResponse],
    summary="Send WhatsApp Text Message",
    description="Transmits an outbound text message to a WhatsApp user via Meta Cloud API.",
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


@router.post(
    "/webhook",
    response_model=StandardResponse[dict[str, Any]],
    summary="Receive WhatsApp Webhook Event",
    description=(
        "Receives, cryptographically verifies, and parses incoming webhook notifications from Meta."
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
    whatsapp_service: WhatsAppService = Depends(get_whatsapp_service),
) -> StandardResponse[dict[str, Any]]:
    """Ingest incoming WhatsApp webhook payload with cryptographic verification."""
    body_bytes = await request.body()

    # If App Secret is configured, enforce strict HMAC-SHA256 signature verification
    if settings.WHATSAPP_APP_SECRET:
        is_valid = verify_meta_signature(
            payload=body_bytes,
            signature_header=x_hub_signature_256,
            app_secret=settings.WHATSAPP_APP_SECRET,
        )
        if not is_valid:
            logger.warning("Rejected webhook event due to invalid HMAC-SHA256 signature.")
            raise SignatureVerificationError("Invalid or missing X-Hub-Signature-256 header.")

    # Parse and validate incoming event payload structure
    raw_payload: dict[str, Any] = await request.json()
    webhook_event = whatsapp_service.parse_webhook_event(raw_payload)

    logger.info(
        "Successfully received WhatsApp webhook event for object: %s (entries: %d)",
        webhook_event.object,
        len(webhook_event.entry),
    )

    return StandardResponse(
        success=True,
        data={
            "status": "received",
            "object": webhook_event.object,
            "entry_count": len(webhook_event.entry),
        },
    )
