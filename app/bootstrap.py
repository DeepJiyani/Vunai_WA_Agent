"""Long-lived clients for the API process, built once and shared."""

from dataclasses import dataclass

import httpx

from app.core.config import Settings
from app.integrations.http import new_http_client
from app.integrations.whatsapp_client import WhatsAppClient
from app.services.ai_service import AIService
from app.services.whatsapp_service import WhatsAppService
from app.vault.service import Vault


@dataclass
class AppServices:
    settings: Settings
    http: httpx.AsyncClient
    whatsapp: WhatsAppService
    ai: AIService
    vault: Vault | None = None


def build_services(settings: Settings, http: httpx.AsyncClient | None = None) -> AppServices:
    """Create the shared clients. Makes no network calls."""
    http = http or new_http_client()
    whatsapp = WhatsAppService(settings, WhatsAppClient(settings, http))
    return AppServices(
        settings=settings,
        http=http,
        whatsapp=whatsapp,
        ai=AIService(settings),
        vault=Vault.from_settings(settings),
    )


async def close_services(services: AppServices) -> None:
    await services.http.aclose()
