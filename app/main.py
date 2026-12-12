"""FastAPI application entry point, lifecycle management, and exception handlers."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager, suppress
from datetime import datetime

import asyncpg
from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.pages import router as pages_router
from app.api.router import api_router
from app.bootstrap import build_services, close_services
from app.core.config import Settings, get_settings
from app.core.constants import APP_NAME, APP_VERSION
from app.core.exceptions import AppException
from app.core.logging import get_logger, setup_logging
from app.core.startup_checks import ConfigError, check_startup_config
from app.db.migrate import assert_schema_current
from app.db.pool import API_SERVER_SETTINGS, create_pool
from app.db.repos import heartbeats
from app.schemas.common import ErrorDetail, StandardResponse, get_utc_now
from app.vault.service import Vault, vault_problems

logger = get_logger("app.main")

API_HEARTBEAT_SECONDS = 30


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Check config, open the database pool and build the shared clients once."""
    settings: Settings = app.state.settings
    setup_logging(level=settings.LOG_LEVEL, log_dir=settings.LOG_DIR, file_name="api.log")
    check_startup_config(settings)
    logger.info("Starting %s v%s in [%s] mode", APP_NAME, APP_VERSION, settings.ENVIRONMENT)

    pool = await create_pool(
        settings.DATABASE_URL,
        app_name="wa_agent_api",
        command_timeout=5,
        server_settings=API_SERVER_SETTINGS,
    )
    services = build_services(settings)
    heartbeat: asyncio.Task[None] | None = None
    try:
        async with pool.acquire() as conn:
            await assert_schema_current(conn)
            problems = await vault_problems(conn, Vault.from_settings(settings))
            if problems:
                raise ConfigError("Cannot start:\n- " + "\n- ".join(problems))
            started_at = await conn.fetchval("SELECT now()")
        app.state.pool = pool
        app.state.services = services
        heartbeat = asyncio.create_task(_heartbeat(pool, started_at), name="api-heartbeat")
        yield
    finally:
        if heartbeat is not None:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat
        await close_services(services)
        await pool.close()
        logger.info("Shut down %s", APP_NAME)


async def _heartbeat(pool: asyncpg.Pool, started_at: datetime) -> None:
    """Record that the API is up, so the worker knows status webhooks could reach us."""
    while True:
        try:
            async with pool.acquire() as conn:
                await heartbeats.beat(conn, "api", started_at)
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError) as exc:
            logger.warning("API heartbeat failed: %s", type(exc).__name__)
        await asyncio.sleep(API_HEARTBEAT_SECONDS)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the API. Interactive docs exist only when DOCS_ENABLED is true.

    There is no CORS middleware: no browser page on another site calls this API.
    """
    settings = settings or get_settings()
    docs = settings.DOCS_ENABLED

    application = FastAPI(
        title=APP_NAME,
        version=APP_VERSION,
        description="WhatsApp assistant API: Meta webhook, health and admin routes.",
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
        lifespan=lifespan,
    )
    application.state.settings = settings

    # Register custom domain exception handler
    @application.exception_handler(AppException)
    async def app_exception_handler(request: Request, exc: AppException) -> JSONResponse:
        logger.error(
            "Domain exception on %s %s: [%s] %s",
            request.method,
            request.url.path,
            exc.error_code,
            exc.message,
        )
        response_model = StandardResponse[None](
            success=False,
            data=None,
            error=ErrorDetail(code=exc.error_code, message=exc.message, details=exc.details),
            timestamp=get_utc_now(),
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=response_model.model_dump(mode="json"),
        )

    # Register Pydantic request validation error handler
    @application.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        logger.warning(
            "Validation error on %s %s: %s",
            request.method,
            request.url.path,
            exc.errors(),
        )
        response_model = StandardResponse[None](
            success=False,
            data=None,
            error=ErrorDetail(
                code="VALIDATION_ERROR",
                message="Request payload validation failed",
                details=exc.errors(),
            ),
            timestamp=get_utc_now(),
        )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=response_model.model_dump(mode="json"),
        )

    # Register fallback unexpected exception handler
    @application.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled server exception on %s %s", request.method, request.url.path)
        response_model = StandardResponse[None](
            success=False,
            data=None,
            error=ErrorDetail(
                code="INTERNAL_SERVER_ERROR",
                message="An unexpected internal server error occurred.",
                details=str(exc) if settings.ENVIRONMENT == "development" else None,
            ),
            timestamp=get_utc_now(),
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=response_model.model_dump(mode="json"),
        )

    # Mount API routers
    application.include_router(api_router)
    application.include_router(pages_router)  # one-time-link pages (Phase 7)

    return application


app = create_app()
