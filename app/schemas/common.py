"""Shared standardized response models and health schemas."""

from datetime import UTC, datetime
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


def get_utc_now() -> datetime:
    """Return current timezone-aware UTC datetime."""
    return datetime.now(UTC)


class ErrorDetail(BaseModel):
    """Detailed error structure in API responses."""

    code: str = Field(description="Machine-readable error identifier")
    message: str = Field(description="Human-readable error description")
    details: Any = Field(default=None, description="Additional context or validation details")


class StandardResponse(BaseModel, Generic[T]):
    """Unified API response wrapper for consistent output format."""

    success: bool = Field(description="Indicates whether the request succeeded")
    data: T | None = Field(default=None, description="Response payload when success is True")
    error: ErrorDetail | None = Field(
        default=None, description="Error payload when success is False"
    )
    timestamp: datetime = Field(
        default_factory=get_utc_now,
        description="UTC response generation timestamp",
    )


class ProviderHealth(BaseModel):
    """Health status representation of an individual external provider."""

    configured: bool = Field(description="Whether required credentials are provided in settings")
    connected: bool | None = Field(
        default=None,
        description="True/False if live connection probe ran; None if probe skipped",
    )
    status: str = Field(
        description="Current provider status: ready, not_configured, connected, or unreachable"
    )
    details: str | None = Field(default=None, description="Diagnostic detail or failure reason")


class PublicHealthData(BaseModel):
    """What anyone may see: the app is up, and which version runs."""

    status: str = Field(description="Overall application health status ('healthy' or 'degraded')")
    version: str = Field(description="Application version")


class HealthData(PublicHealthData):
    """Full health data, shown only with the admin key."""

    environment: str = Field(description="Current running environment")
    providers: dict[str, ProviderHealth] = Field(
        description="Health and configuration status per external provider"
    )
