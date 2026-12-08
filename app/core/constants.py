"""Application-wide constants and default configurations."""

from typing import Final

# API Versioning & Routing
API_V1_PREFIX: Final[str] = "/api/v1"
APP_NAME: Final[str] = "Modular WhatsApp AI API Integration Backend"
APP_VERSION: Final[str] = "0.1.0"

# External API Base URLs
META_GRAPH_BASE_URL: Final[str] = "https://graph.facebook.com"
OPENROUTER_DEFAULT_BASE_URL: Final[str] = "https://openrouter.ai/api/v1"
NVIDIA_NIM_DEFAULT_BASE_URL: Final[str] = "https://integrate.api.nvidia.com/v1"

# Request Timeouts & Generation Defaults
DEFAULT_HTTP_TIMEOUT: Final[float] = 30.0
AI_REQUEST_TIMEOUT: Final[float] = 60.0
HEALTH_PROBE_TIMEOUT: Final[float] = 5.0
ANTHROPIC_DEFAULT_MAX_TOKENS: Final[int] = 1024

# Header Constants
META_SIGNATURE_HEADER: Final[str] = "X-Hub-Signature-256"
ADMIN_KEY_HEADER: Final[str] = "X-Admin-Key"
