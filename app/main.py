"""FastAPI application entry point, lifecycle management, and exception handlers."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.router import api_router
from app.core.config import get_settings
from app.core.constants import APP_NAME, APP_VERSION
from app.core.exceptions import AppException
from app.core.logging import get_logger, setup_logging
from app.schemas.common import ErrorDetail, StandardResponse, get_utc_now

logger = get_logger("app.main")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Application startup and shutdown lifecycle manager."""
    settings = get_settings()
    setup_logging(level=settings.LOG_LEVEL)
    logger.info("Starting %s v%s in [%s] mode", APP_NAME, APP_VERSION, settings.ENVIRONMENT)

    yield

    logger.info("Shutting down %s", APP_NAME)


def create_app() -> FastAPI:
    """Application factory for FastAPI instance."""
    settings = get_settings()

    application = FastAPI(
        title=APP_NAME,
        version=APP_VERSION,
        description=(
            "Production-ready modular backend integrating WhatsApp Cloud API, "
            "OpenAI, Gemini, and OpenRouter."
        ),
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    # Configure CORS middleware
    application.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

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
