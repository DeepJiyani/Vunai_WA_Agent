"""Domain exception hierarchy for standardized error handling."""

from typing import Any


class AppException(Exception):
    """Base application exception with HTTP mapping metadata."""

    def __init__(
        self,
        message: str,
        status_code: int = 500,
        error_code: str = "INTERNAL_SERVER_ERROR",
        details: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.error_code = error_code
        self.details = details


class AuthenticationError(AppException):
    """Raised when authentication with an external provider fails."""

    def __init__(self, message: str = "Authentication failed", details: Any = None) -> None:
        super().__init__(
            message=message,
            status_code=401,
            error_code="AUTHENTICATION_FAILED",
            details=details,
        )


class AdminKeyError(AppException):
    """Raised when an admin route is called without the right X-Admin-Key header."""

    def __init__(self) -> None:
        super().__init__(
            message="A valid X-Admin-Key header is required.",
            status_code=401,
            error_code="ADMIN_KEY_REQUIRED",
        )


class SignatureVerificationError(AppException):
    """Raised when webhook HMAC-SHA256 signature verification fails."""

    def __init__(
        self,
        message: str = "Webhook signature verification failed",
        details: Any = None,
    ) -> None:
        super().__init__(
            message=message,
            status_code=403,
            error_code="INVALID_SIGNATURE",
            details=details,
        )


class ProviderNotConfiguredError(AppException):
    """Raised when a requested external provider is missing required credentials."""

    def __init__(self, provider: str) -> None:
        super().__init__(
            message=f"Provider '{provider}' is not configured. Missing API credentials.",
            status_code=503,
            error_code="PROVIDER_NOT_CONFIGURED",
            details={"provider": provider},
        )


class DatabaseUnavailableError(AppException):
    """The database could not be reached or was too slow; the caller should retry.

    On the webhook this answers 503, so Meta sends the event again later.
    """

    def __init__(self) -> None:
        super().__init__(
            message="The database is not available right now. Please retry.",
            status_code=503,
            error_code="DATABASE_UNAVAILABLE",
        )


class UserNotInvitedError(AppException):
    """A message was addressed to a number that is not an invited or active user."""

    def __init__(self) -> None:
        super().__init__(
            message="This number is not an invited user. Invite it first: scripts/add_user.py",
            status_code=404,
            error_code="USER_NOT_INVITED",
        )


class ProviderNotFoundError(AppException):
    """Raised when an unrecognized provider name is requested."""

    def __init__(self, provider: str) -> None:
        super().__init__(
            message=(
                f"Unknown provider '{provider}'. "
                "Available providers: openai, gemini, openrouter, nvidia_nim, claude."
            ),
            status_code=400,
            error_code="PROVIDER_NOT_FOUND",
            details={"provider": provider},
        )


class IntegrationError(AppException):
    """Base exception for external third-party API communication failures."""

    def __init__(
        self,
        provider: str,
        message: str,
        status_code: int = 502,
        error_code: str = "INTEGRATION_ERROR",
        details: Any = None,
    ) -> None:
        super().__init__(
            message=f"[{provider}] {message}",
            status_code=status_code,
            error_code=error_code,
            details=details,
        )
        self.provider = provider


class WhatsAppIntegrationError(IntegrationError):
    """Raised on Meta WhatsApp Cloud API communication failure."""

    def __init__(self, message: str, status_code: int = 502, details: Any = None) -> None:
        super().__init__(
            provider="WhatsApp",
            message=message,
            status_code=status_code,
            error_code="WHATSAPP_API_ERROR",
            details=details,
        )


class OpenAIIntegrationError(IntegrationError):
    """Raised on OpenAI API communication failure."""

    def __init__(self, message: str, status_code: int = 502, details: Any = None) -> None:
        super().__init__(
            provider="OpenAI",
            message=message,
            status_code=status_code,
            error_code="OPENAI_API_ERROR",
            details=details,
        )


class GeminiIntegrationError(IntegrationError):
    """Raised on Google Gemini API communication failure."""

    def __init__(self, message: str, status_code: int = 502, details: Any = None) -> None:
        super().__init__(
            provider="Gemini",
            message=message,
            status_code=status_code,
            error_code="GEMINI_API_ERROR",
            details=details,
        )


class OpenRouterIntegrationError(IntegrationError):
    """Raised on OpenRouter API communication failure."""

    def __init__(self, message: str, status_code: int = 502, details: Any = None) -> None:
        super().__init__(
            provider="OpenRouter",
            message=message,
            status_code=status_code,
            error_code="OPENROUTER_API_ERROR",
            details=details,
        )


class NvidiaNimIntegrationError(IntegrationError):
    """Raised on NVIDIA NIM API communication failure."""

    def __init__(self, message: str, status_code: int = 502, details: Any = None) -> None:
        super().__init__(
            provider="NvidiaNim",
            message=message,
            status_code=status_code,
            error_code="NVIDIA_NIM_API_ERROR",
            details=details,
        )


class ClaudeIntegrationError(IntegrationError):
    """Raised on Anthropic Claude API communication failure."""

    def __init__(self, message: str, status_code: int = 502, details: Any = None) -> None:
        super().__init__(
            provider="Claude",
            message=message,
            status_code=status_code,
            error_code="CLAUDE_API_ERROR",
            details=details,
        )


class RateLimitExceededError(IntegrationError):
    """Raised when an external API rate limit is reached."""

    def __init__(
        self,
        provider: str,
        message: str = "Rate limit exceeded",
        details: Any = None,
    ) -> None:
        super().__init__(
            provider=provider,
            message=message,
            status_code=429,
            error_code="RATE_LIMIT_EXCEEDED",
            details=details,
        )
