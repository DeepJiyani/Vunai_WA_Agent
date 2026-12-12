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
from app.core.exceptions import (
    DatabaseUnavailableError,
    SignatureVerificationError,
    UserNotInvitedError,
)
from app.core.logging import get_logger
from app.core.security import verify_meta_signature
from app.messaging.inbound import save_message, save_status
from app.messaging.outbound import queue_admin_text
from app.messaging.parse import InboundMessage, parse_webhook
from app.schemas.common import StandardResponse
from app.schemas.whatsapp import (
    QueuedMessageResponse,
    SendTextMessageRequest,
)
from app.services.whatsapp_service import WhatsAppService
from app.utils.helpers import sanitize_phone_number

logger = get_logger("api.v1.whatsapp")
router = APIRouter(prefix="/whatsapp", tags=["WhatsApp Cloud API"])

# Errors that mean "the database cannot take this right now": answer 503 so Meta
# sends the event again later. Items saved before the error are duplicates then.
_DATABASE_ERRORS = (asyncpg.PostgresError, asyncpg.InterfaceError, OSError)  # incl. TimeoutError


@router.post(
    "/messages/text",
    status_code=202,
    response_model=StandardResponse[QueuedMessageResponse],
    summary="Queue a WhatsApp Text Message",
    description=(
        "Queues a text for an invited or active user; the worker sends it under the "
        "user's lock, like any reply. Outside the user's 24-hour window it is held "
        "until they write. Admin only: needs the X-Admin-Key header."
    ),
    dependencies=[Depends(require_admin)],
)
async def queue_text_message_endpoint(
    request: SendTextMessageRequest = Body(...),
    pool: asyncpg.Pool = Depends(get_pool),
) -> StandardResponse[QueuedMessageResponse]:
    """Queue an outbound text. Nothing is sent from the API process (rule 3)."""
    phone = sanitize_phone_number(request.recipient)
    try:
        outbound_id = await queue_admin_text(pool, phone=phone, body=request.message)
    except _DATABASE_ERRORS as exc:
        raise DatabaseUnavailableError() from exc
    if outbound_id is None:
        raise UserNotInvitedError()
    logger.info("Admin message %s queued for ...%s", outbound_id, phone[-4:])
    return StandardResponse(success=True, data=QueuedMessageResponse(outbound_id=outbound_id))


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


def _log_message(message: InboundMessage, outcome: str) -> None:
    """Log a served user's message without logging what they wrote."""
    sender = message.phone or message.wa_user_id or ""
    logger.info(
        "WhatsApp message %s: id=%s type=%s from=...%s",
        outcome,
        message.wa_message_id,
        message.type,
        sender[-4:],
    )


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

    pool = get_pool(request)
    services = getattr(request.app.state, "services", None)
    vault = services.vault if services is not None else None
    saved = ignored = 0
    try:
        for message in event.messages:
            outcome = (await save_message(pool, message, vault)).outcome
            saved += outcome == "saved"
            ignored += outcome == "ignored"
            if outcome != "ignored":  # people who are not invited leave no trace
                _log_message(message, outcome)
        for status in event.statuses:
            if await save_status(pool, status):
                logger.info(
                    "WhatsApp status update: id=%s status=%s", status.wa_message_id, status.status
                )
    except _DATABASE_ERRORS as exc:
        logger.error("Could not save webhook event (%s); answering 503", type(exc).__name__)
        raise DatabaseUnavailableError() from exc

    return StandardResponse(
        success=True,
        data={
            "status": "received",
            "messages": len(event.messages),
            "saved": saved,
            "ignored": ignored,
            "statuses": len(event.statuses),
        },
    )
