"""Health check endpoints reporting application and provider status."""

from fastapi import APIRouter, Depends, Query

from app.api.dependencies import get_ai_service, get_app_settings, get_whatsapp_service
from app.core.config import Settings
from app.core.constants import APP_VERSION
from app.schemas.common import HealthData, ProviderHealth, StandardResponse
from app.services.ai_service import AIService
from app.services.whatsapp_service import WhatsAppService

router = APIRouter(prefix="/health", tags=["Health"])


def _build_provider_health(
    configured: bool,
    connected: bool | None,
    configured_details: str,
    missing_details: str,
) -> ProviderHealth:
    """Build standardized ProviderHealth status distinguishing configured vs connected."""
    status = "not_configured"
    if configured:
        if connected is None:
            status = "ready"
        else:
            status = "connected" if connected else "unreachable"

    return ProviderHealth(
        configured=configured,
        connected=connected,
        status=status,
        details=configured_details if configured else missing_details,
    )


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

    providers: dict[str, ProviderHealth] = {
        "whatsapp": _build_provider_health(
            configured=settings.is_whatsapp_configured,
            connected=wa_connected,
            configured_details="Credentials present",
            missing_details="Missing META_ACCESS_TOKEN or WHATSAPP_PHONE_NUMBER_ID",
        ),
    }

    ai_provider_specs = (
        ("openai", settings.is_openai_configured, settings.OPENAI_DEFAULT_MODEL, "OPENAI_API_KEY"),
        ("gemini", settings.is_gemini_configured, settings.GEMINI_DEFAULT_MODEL, "GEMINI_API_KEY"),
        (
            "openrouter",
            settings.is_openrouter_configured,
            settings.OPENROUTER_DEFAULT_MODEL,
            "OPENROUTER_API_KEY",
        ),
        (
            "nvidia_nim",
            settings.is_nvidia_nim_configured,
            settings.NVIDIA_NIM_DEFAULT_MODEL,
            "NVIDIA_API_KEY",
        ),
        (
            "claude",
            settings.is_anthropic_configured,
            settings.ANTHROPIC_DEFAULT_MODEL,
            "ANTHROPIC_API_KEY",
        ),
    )

    for name, is_configured, default_model, key_env_var in ai_provider_specs:
        conn = ai_connected_map.get(name) if check_connectivity else None
        providers[name] = _build_provider_health(
            configured=is_configured,
            connected=conn,
            configured_details=f"Configured model: {default_model}",
            missing_details=f"Missing {key_env_var}",
        )

    health_data = HealthData(
        status="healthy",
        environment=settings.ENVIRONMENT,
        version=APP_VERSION,
        providers=providers,
    )

    return StandardResponse(success=True, data=health_data)
