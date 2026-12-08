"""Long-lived clients, built once per process (API and worker) and shared."""

from dataclasses import dataclass

import httpx

from app.core.config import Settings
from app.core.constants import DEFAULT_HTTP_TIMEOUT
from app.integrations.whatsapp_client import WhatsAppClient
from app.services.ai_service import AIService
from app.services.whatsapp_service import WhatsAppService


@dataclass
class AppServices:
    settings: Settings
    http: httpx.AsyncClient
    whatsapp: WhatsAppService
    ai: AIService


def build_services(settings: Settings, http: httpx.AsyncClient | None = None) -> AppServices:
    """Create the shared clients. Makes no network calls."""
    http = http or httpx.AsyncClient(timeout=DEFAULT_HTTP_TIMEOUT)
    whatsapp = WhatsAppService(settings, WhatsAppClient(settings, http))
    return AppServices(settings=settings, http=http, whatsapp=whatsapp, ai=AIService(settings))


async def close_services(services: AppServices) -> None:
    await services.http.aclose()
