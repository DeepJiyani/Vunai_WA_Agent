"""Health check endpoints reporting application and provider status."""

from fastapi import APIRouter, Depends, Query

from app.api.dependencies import get_ai_service, get_app_settings, get_whatsapp_service
from app.core.config import Settings
from app.core.constants import APP_VERSION
from app.schemas.common import HealthData, ProviderHealth, StandardResponse
from app.services.ai_service import AIService
from app.services.whatsapp_service import WhatsAppService

router = APIRouter(prefix="/health", tags=["Health"])


@router.get(
    "",
    response_model=StandardResponse[HealthData],
    summary="Application Health Status",
    description=(
        "Returns service health and reports whether each external provider "
        "is configured and/or connected."
    ),
)
async def get_health_status(
    check_connectivity: bool = Query(
        default=False,
        description="Whether to perform active network connectivity checks against providers.",
    ),
    settings: Settings = Depends(get_app_settings),
    ai_service: AIService = Depends(get_ai_service),
    whatsapp_service: WhatsAppService = Depends(get_whatsapp_service),
) -> StandardResponse[HealthData]:
    """Retrieve overall health and granular provider configuration/connection state."""
    wa_connected: bool | None = None
    ai_connected_map: dict[str, bool] = {}

    if check_connectivity:
        wa_connected = await whatsapp_service.check_connection()
        ai_connected_map = await ai_service.check_all_connections()

    providers: dict[str, ProviderHealth] = {}

    # WhatsApp Cloud API status
    wa_configured = settings.is_whatsapp_configured
    wa_status = "not_configured"
    if wa_configured:
        if wa_connected is None:
            wa_status = "ready"
        else:
            wa_status = "connected" if wa_connected else "unreachable"
    providers["whatsapp"] = ProviderHealth(
        configured=wa_configured,
        connected=wa_connected,
        status=wa_status,
        details=(
            "Credentials present"
            if wa_configured
            else "Missing META_ACCESS_TOKEN or WHATSAPP_PHONE_NUMBER_ID"
        ),
    )

    # OpenAI API status
    openai_configured = settings.is_openai_configured
    openai_conn = ai_connected_map.get("openai") if check_connectivity else None
    openai_status = "not_configured"
    if openai_configured:
        openai_status = (
            "ready" if openai_conn is None else ("connected" if openai_conn else "unreachable")
        )
    providers["openai"] = ProviderHealth(
        configured=openai_configured,
        connected=openai_conn,
        status=openai_status,
        details=(
            f"Configured model: {settings.OPENAI_DEFAULT_MODEL}"
            if openai_configured
            else "Missing OPENAI_API_KEY"
        ),
    )

    # Google Gemini API status
    gemini_configured = settings.is_gemini_configured
    gemini_conn = ai_connected_map.get("gemini") if check_connectivity else None
    gemini_status = "not_configured"
    if gemini_configured:
        gemini_status = (
            "ready" if gemini_conn is None else ("connected" if gemini_conn else "unreachable")
        )
    providers["gemini"] = ProviderHealth(
        configured=gemini_configured,
        connected=gemini_conn,
        status=gemini_status,
        details=(
            f"Configured model: {settings.GEMINI_DEFAULT_MODEL}"
            if gemini_configured
            else "Missing GEMINI_API_KEY"
        ),
    )

    # OpenRouter API status
    openrouter_configured = settings.is_openrouter_configured
    openrouter_conn = ai_connected_map.get("openrouter") if check_connectivity else None
    openrouter_status = "not_configured"
    if openrouter_configured:
        openrouter_status = (
            "ready"
            if openrouter_conn is None
            else ("connected" if openrouter_conn else "unreachable")
        )
    providers["openrouter"] = ProviderHealth(
        configured=openrouter_configured,
        connected=openrouter_conn,
        status=openrouter_status,
        details=(
            f"Configured model: {settings.OPENROUTER_DEFAULT_MODEL}"
            if openrouter_configured
            else "Missing OPENROUTER_API_KEY"
        ),
    )

    # NVIDIA NIM API status
    nvidia_configured = settings.is_nvidia_nim_configured
    nvidia_conn = ai_connected_map.get("nvidia_nim") if check_connectivity else None
    nvidia_status = "not_configured"
    if nvidia_configured:
        nvidia_status = (
            "ready" if nvidia_conn is None else ("connected" if nvidia_conn else "unreachable")
        )
    providers["nvidia_nim"] = ProviderHealth(
        configured=nvidia_configured,
        connected=nvidia_conn,
        status=nvidia_status,
        details=(
            f"Configured model: {settings.NVIDIA_NIM_DEFAULT_MODEL}"
            if nvidia_configured
            else "Missing NVIDIA_API_KEY"
        ),
    )

    health_data = HealthData(
        status="healthy",
        environment=settings.ENVIRONMENT,
        version=APP_VERSION,
        providers=providers,
    )

    return StandardResponse(success=True, data=health_data)
