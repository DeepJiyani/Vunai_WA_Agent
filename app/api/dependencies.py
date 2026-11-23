"""FastAPI dependency injection providers for settings and application services."""

from fastapi import Depends

from app.core.config import Settings, get_settings
from app.services.ai_service import AIService
from app.services.whatsapp_service import WhatsAppService


def get_app_settings() -> Settings:
    """Dependency provider for cached application settings."""
    return get_settings()


def get_ai_service(settings: Settings = Depends(get_app_settings)) -> AIService:
    """Dependency provider for AIService instance."""
    return AIService(settings=settings)


def get_whatsapp_service(
    settings: Settings = Depends(get_app_settings),
) -> WhatsAppService:
    """Dependency provider for WhatsAppService instance."""
    return WhatsAppService(settings=settings)
