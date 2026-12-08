"""FastAPI dependencies: settings, the database pool, shared services, the admin-key check."""

import asyncpg
from fastapi import Depends, Header, Request

from app.bootstrap import AppServices
from app.core.config import Settings
from app.core.constants import ADMIN_KEY_HEADER
from app.core.exceptions import AdminKeyError, DatabaseUnavailableError
from app.core.security import admin_key_matches
from app.services.ai_service import AIService
from app.services.whatsapp_service import WhatsAppService


def get_app_settings(request: Request) -> Settings:
    """The settings the app was created with."""
    return request.app.state.settings


def get_services(request: Request) -> AppServices:
    """The clients built once at startup (see app.main lifespan)."""
    services = getattr(request.app.state, "services", None)
    if services is None:
        raise RuntimeError("Services are not ready: the app was not started through its lifespan")
    return services


def get_pool(request: Request) -> asyncpg.Pool:
    """The database pool opened at startup (see app.main lifespan)."""
    pool = getattr(request.app.state, "pool", None)
    if pool is None:
        raise DatabaseUnavailableError()
    return pool


def get_ai_service(services: AppServices = Depends(get_services)) -> AIService:
    return services.ai


def get_whatsapp_service(services: AppServices = Depends(get_services)) -> WhatsAppService:
    return services.whatsapp


def is_admin(
    settings: Settings = Depends(get_app_settings),
    admin_key: str | None = Header(default=None, alias=ADMIN_KEY_HEADER),
) -> bool:
    """True when the request carries the configured admin key."""
    return admin_key_matches(admin_key, settings.ADMIN_API_KEY)


def require_admin(admin: bool = Depends(is_admin)) -> None:
    """Refuse the request unless it carries the admin key."""
    if not admin:
        raise AdminKeyError()
