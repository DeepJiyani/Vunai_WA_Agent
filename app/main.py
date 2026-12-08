"""FastAPI application entry point, lifecycle management, and exception handlers."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.router import api_router
from app.bootstrap import build_services, close_services
from app.core.config import Settings, get_settings
from app.core.constants import APP_NAME, APP_VERSION
from app.core.exceptions import AppException
from app.core.logging import get_logger, setup_logging
from app.core.startup_checks import check_startup_config
from app.db.migrate import assert_schema_current
from app.db.pool import create_pool
from app.schemas.common import ErrorDetail, StandardResponse, get_utc_now

logger = get_logger("app.main")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Check config, open the database pool and build the shared clients once."""
    settings: Settings = app.state.settings
    setup_logging(level=settings.LOG_LEVEL, log_dir=settings.LOG_DIR, file_name="api.log")
    check_startup_config(settings)
    logger.info("Starting %s v%s in [%s] mode", APP_NAME, APP_VERSION, settings.ENVIRONMENT)

    pool = await create_pool(settings.DATABASE_URL, app_name="wa_agent_api")
    services = build_services(settings)
    try:
        async with pool.acquire() as conn:
            await assert_schema_current(conn)
        app.state.pool = pool
        app.state.services = services
        yield
    finally:
        await close_services(services)
        await pool.close()
        logger.info("Shut down %s", APP_NAME)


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

    return application


app = create_app()
