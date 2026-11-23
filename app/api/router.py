"""Master API router aggregating versioned route endpoints."""

from fastapi import APIRouter

from app.api.v1.ai import router as ai_router
from app.api.v1.health import router as health_router
from app.api.v1.whatsapp import router as whatsapp_router
from app.core.constants import API_V1_PREFIX

api_router = APIRouter(prefix=API_V1_PREFIX)

# Register v1 routes
api_router.include_router(health_router)
api_router.include_router(ai_router)
api_router.include_router(whatsapp_router)
