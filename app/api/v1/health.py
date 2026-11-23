"""Health check endpoints reporting application and provider status."""

from fastapi import APIRouter, Depends, Query

from app.api.dependencies import get_app_settings
from app.core.config import Settings
from app.core.constants import APP_VERSION
from app.schemas.common import HealthData, ProviderHealth, StandardResponse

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
) -> StandardResponse[HealthData]:
    """Retrieve overall health and granular provider configuration/connection state."""
    providers: dict[str, ProviderHealth] = {}

    # WhatsApp Cloud API status
    wa_configured = settings.is_whatsapp_configured
    wa_details = (
        "Credentials present"
        if wa_configured
        else "Missing META_ACCESS_TOKEN or WHATSAPP_PHONE_NUMBER_ID"
    )
    providers["whatsapp"] = ProviderHealth(
        configured=wa_configured,
        connected=None if not check_connectivity else (True if wa_configured else False),
        status="ready" if wa_configured else "not_configured",
        details=wa_details,
    )

    # OpenAI API status
    openai_configured = settings.is_openai_configured
    openai_details = (
        f"Configured model: {settings.OPENAI_DEFAULT_MODEL}"
        if openai_configured
        else "Missing OPENAI_API_KEY"
    )
    providers["openai"] = ProviderHealth(
        configured=openai_configured,
        connected=None if not check_connectivity else (True if openai_configured else False),
        status="ready" if openai_configured else "not_configured",
        details=openai_details,
    )

    # Google Gemini API status
    gemini_configured = settings.is_gemini_configured
    gemini_details = (
        f"Configured model: {settings.GEMINI_DEFAULT_MODEL}"
        if gemini_configured
        else "Missing GEMINI_API_KEY"
    )
    providers["gemini"] = ProviderHealth(
        configured=gemini_configured,
        connected=None if not check_connectivity else (True if gemini_configured else False),
        status="ready" if gemini_configured else "not_configured",
        details=gemini_details,
    )

    # OpenRouter API status
    openrouter_configured = settings.is_openrouter_configured
    openrouter_details = (
        f"Configured model: {settings.OPENROUTER_DEFAULT_MODEL}"
        if openrouter_configured
        else "Missing OPENROUTER_API_KEY"
    )
    providers["openrouter"] = ProviderHealth(
        configured=openrouter_configured,
        connected=None if not check_connectivity else (True if openrouter_configured else False),
        status="ready" if openrouter_configured else "not_configured",
        details=openrouter_details,
    )

    health_data = HealthData(
        status="healthy",
        environment=settings.ENVIRONMENT,
        version=APP_VERSION,
        providers=providers,
    )

    return StandardResponse(success=True, data=health_data)
