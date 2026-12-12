"""Centralized application configuration using Pydantic Settings."""

from functools import lru_cache
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.constants import (
    META_GRAPH_BASE_URL as DEFAULT_META_GRAPH_BASE_URL,
)
from app.core.constants import (
    NVIDIA_NIM_DEFAULT_BASE_URL,
    OPENROUTER_DEFAULT_BASE_URL,
)


class ModelLimits(BaseModel):
    """A model's free-tier request limits (docs/llm_limits.md)."""

    per_minute: int = Field(gt=0)
    per_day: int = Field(gt=0)  # for reference only: the provider's refusal ends the day


def _default_llm_limits() -> dict[str, ModelLimits]:
    small = ModelLimits(per_minute=5, per_day=20)
    return {
        "gemini-3.5-flash-lite": ModelLimits(per_minute=15, per_day=500),
        "gemini-3.1-flash-lite": ModelLimits(per_minute=15, per_day=500),
        "gemini-3.6-flash": small,
        "gemini-3.8-flash": small,
        "gemini-4-hydrogen": small,
        "gemini-embedding-001": ModelLimits(per_minute=100, per_day=1000),
    }


class Settings(BaseSettings):
    """Application settings loaded from environment variables and .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Server Configuration
    ENVIRONMENT: Literal["development", "staging", "production", "testing"] = "development"
    HOST: str = "127.0.0.1"
    PORT: int = 8000
    LOG_LEVEL: str = "INFO"

    # PostgreSQL
    DATABASE_URL: str = Field(default="", description="Main database (asyncpg DSN)")
    TEST_DATABASE_URL: str = Field(
        default="", description="Test database; its name must end in _test"
    )

    # Public address and local time
    PUBLIC_BASE_URL: str = Field(
        default="", description="Public HTTPS address, e.g. https://chat.vunarc.com"
    )
    APP_TIMEZONE: str = Field(default="Asia/Kolkata", description="IANA time zone for users")

    # Assistant models: one setting per role, because free limits are counted per model.
    # "fake" answers without a network or quota, for tests and local runs only.
    LLM_PROVIDER: Literal["gemini", "fake"] = "gemini"
    FAKE_LLM_SCRIPT: str = Field(
        default="", description="With the fake model: a JSON file of answers by step of a run"
    )
    AGENT_MODEL: str = Field(default="gemini-3.5-flash-lite", description="Main agent loop")
    UTILITY_MODEL: str = Field(
        default="gemini-3.5-flash-lite", description="Summaries and fact extraction"
    )
    EMBEDDING_MODEL: str = Field(
        default="gemini-embedding-001", description="Vectors of the stored facts"
    )
    EMBEDDING_DIMENSIONS: int = Field(
        default=768, gt=0, le=2000, description="Size of those vectors"
    )
    FIREWALL_MODEL: str = Field(
        default="gemini-3.5-flash-lite", description="Reads outside content (Phase 5)"
    )
    FIREWALL_FALLBACK_MODEL: str = Field(
        default="gemini-3.5-flash-lite",
        description="Reads outside content when FIREWALL_MODEL is overloaded",
    )
    BROWSER_MODEL: str = Field(
        default="gemini-3.5-flash-lite", description="Browser sub-agent (Phase 8)"
    )
    # JSON in .env, e.g. {"gemini-3.5-flash-lite": {"per_minute": 15, "per_day": 500}}.
    # A model not listed gets the smallest free-tier limits (5 a minute, 20 a day).
    LLM_LIMITS: dict[str, ModelLimits] = Field(
        default_factory=_default_llm_limits, description="Request limits per model"
    )

    # Chat worker
    WORKER_CONCURRENCY: int = Field(default=4, gt=0, description="Users answered at once")
    CHAT_QUIET_SECONDS: float = Field(
        default=2.5, ge=0, description="Reply once the user has been quiet this long"
    )
    CHAT_MAX_WAIT_SECONDS: float = Field(
        default=8.0, ge=0, description="...or this long after their first unanswered message"
    )
    LOCK_TTL_SECONDS: int = Field(default=60, ge=20, description="Lease on a user's lock")
    CONTEXT_TOKEN_BUDGET: int = Field(
        default=15500, ge=3000, description="Input tokens of one chat call, as Gemini counts them"
    )
    SESSION_GAP_MINUTES: int = Field(
        default=45, gt=0, description="A longer gap between a user's messages starts a new session"
    )
    MESSAGE_RETENTION_DAYS: int = Field(
        default=90,
        ge=1,
        description="Messages of closed sessions are deleted after this; summaries and facts stay",
    )
    LATE_REPLY_MINUTES: int = Field(
        default=15, gt=0, description="Older messages get a 'sorry for the delay' note"
    )
    SEND_DOUBT_GRACE_SECONDS: int = Field(
        default=120, ge=5, description="Wait this long for a status before checking a send"
    )
    AGENT_MAX_MODEL_CALLS: int = Field(
        default=8, ge=2, le=20, description="Model calls of one agent run; the last has no tools"
    )
    AGENT_MAX_WORK_SECONDS: float = Field(
        default=150.0, ge=20, le=300, description="Working time of one agent run"
    )
    REMINDER_LATE_HOURS: float = Field(
        default=6.0, gt=0, le=48, description="A reminder later than this is missed, not sent"
    )
    REMINDER_SILENCE_DAYS: float = Field(
        default=3.0, gt=0, description="A repeat asks whether to go on after this much silence"
    )
    REMINDER_ANSWER_HOURS: float = Field(
        default=12.0, gt=0, description="No answer to that question in this time stops it"
    )
    REMINDER_STOPPED_KEEP_DAYS: int = Field(
        default=30, ge=1, description="A stopped reminder is deleted after this many days"
    )
    REMINDER_CHECK_TEMPLATE: str = Field(
        default="",
        description="The approved template that asks whether to go on (reminder_check_v1); "
        "empty: not approved yet, and a silent repeat stops without asking",
    )
    UPDATE_TEMPLATE: str = Field(
        default="",
        description="The approved Utility template that tells a user a task result waits "
        "outside the 24-hour window (update_v3); empty: the result waits for their next "
        "message without a notice",
    )
    AGENT_DAILY_CALLS_PER_USER: int | None = Field(
        default=None, gt=0, description="Model calls a user may cause a day; unset = no cap"
    )

    # Web search and pages (Phase 5)
    TAVILY_API_KEY: str = Field(default="", description="Empty: the web tools are not offered")
    TAVILY_BASE_URL: str = Field(default="https://api.tavily.com", description="Tavily API")
    SEARCH_MONTHLY_LIMIT: int = Field(
        default=900, ge=0, description="Searches a month; Tavily's free plan has about 1,000"
    )
    WEB_USER_DAILY_LIMIT: int = Field(
        default=20, ge=0, description="Web calls (searches and pages) a user may cause a day"
    )
    WEB_PAGE_MAX_BYTES: int = Field(default=2_000_000, gt=0, description="Largest page body")
    # --- The browser (Phase 8) -------------------------------------------------------
    BROWSER_CONCURRENCY: int = Field(default=2, ge=1, le=4, description="Browsers at a time")
    BROWSER_MAX_STEPS: int = Field(default=30, ge=1, le=60, description="Actions per run")
    BROWSER_MAX_SECONDS: int = Field(
        default=300, ge=30, le=900, description="Working time of a run"
    )
    BROWSER_MAX_CALLS: int = Field(default=25, ge=1, le=60, description="Model calls per run")
    BROWSER_RUNS_PER_DAY: int = Field(
        default=10, ge=0, description="Browser runs a user may start a day"
    )
    BROWSER_TRACE_DAYS: int = Field(default=7, ge=1, description="Days a run's trace is kept")
    BROWSER_FIXTURES: bool = Field(
        default=False, description="Send *.fixture.test to the local test sites (development)"
    )
    BROWSER_FIXTURE_PORT: int = Field(default=8765, gt=0, description="The fixture server's port")
    BROWSER_FIXTURE_HOST: str = Field(
        default="127.0.0.1", description="The fixture server's address (tests only)"
    )
    BROWSER_ENABLED: bool = Field(
        default=False,
        description="Give the agent the browse tool; only when the browser worker runs",
    )
    BROWSER_HEADED: bool = Field(default=False, description="Show the browser window (debugging)")

    WEB_FETCH_TIMEOUT_S: float = Field(default=10.0, gt=0, le=20, description="Whole fetch")
    WEB_TEXT_MAX_CHARS: int = Field(
        default=12_000, gt=0, description="Page text the firewall reads, at most"
    )

    # Access control and operations
    ADMIN_API_KEY: str = Field(
        default="", description="X-Admin-Key for admin routes; empty closes them to everyone"
    )
    DATA_HASH_KEY: str = Field(
        default="",
        description="Key of the hashes kept of deleted users' numbers; "
        "python -m scripts.init_env creates it",
    )
    DOCS_ENABLED: bool = Field(default=False, description="Serve /docs, /redoc, /openapi.json")

    # Vault and Google account (Phase 7)
    VAULT_MASTER_KEY: str = Field(
        default="",
        description="The vault's master key (base64, 32 bytes); python -m scripts.vault_key --new "
        "writes it. Keep an offline copy: without it the vault cannot be read",
    )
    VAULT_MASTER_KEY_OLD: str = Field(
        default="", description="The previous master key, only while rotating (vault_key --rotate)"
    )
    GOOGLE_CLIENT_ID: str = Field(default="", description="Google OAuth web client ID")
    GOOGLE_CLIENT_SECRET: str = Field(default="", description="Google OAuth web client secret")
    GOOGLE_AUTH_URL: str = "https://accounts.google.com/o/oauth2/v2/auth"
    GOOGLE_TOKEN_URL: str = "https://oauth2.googleapis.com/token"
    GOOGLE_REVOKE_URL: str = "https://oauth2.googleapis.com/revoke"
    GOOGLE_API_BASE: str = Field(
        default="https://www.googleapis.com",
        description="Calendar and Gmail API base; a stand-in server in tests and evals",
    )
    LINK_TTL_MINUTES: int = Field(default=10, ge=1, le=60)
    LINKS_PER_DAY: int = Field(default=5, ge=1, le=50)
    CONFIRM_TTL_MINUTES: int = Field(default=30, ge=5, le=1440)
    UNDO_MINUTES: int = Field(default=30, ge=1, le=1440)
    LOG_DIR: str = Field(default="", description="Also write rotating log files here")

    # Meta WhatsApp Business Cloud API Configuration
    META_ACCESS_TOKEN: str = Field(default="", description="Meta System User or User Access Token")
    META_GRAPH_API_VERSION: str = Field(
        default="v22.0", description="Meta Graph API Version (e.g., v22.0)"
    )
    WHATSAPP_PHONE_NUMBER_ID: str = Field(
        default="", description="WhatsApp Business Phone Number ID"
    )
    WHATSAPP_ACCOUNT_ID: str = Field(
        default="", description="WhatsApp Business Account ID (WABA ID)"
    )
    WHATSAPP_VERIFY_TOKEN: str = Field(
        default="", description="Custom webhook handshake verification token"
    )
    WHATSAPP_APP_SECRET: str = Field(
        default="", description="Meta App Secret for HMAC-SHA256 signature verification"
    )
    META_GRAPH_BASE_URL: str = Field(
        default=DEFAULT_META_GRAPH_BASE_URL,
        description="Graph API address; tests point it at a local stand-in for Meta",
    )
    WHATSAPP_DRY_RUN: bool = Field(
        default=False,
        description="Print replies in the terminal and send nothing to Meta (local testing)",
    )

    # OpenAI API Configuration
    OPENAI_API_KEY: str = Field(default="", description="OpenAI API Key")
    OPENAI_DEFAULT_MODEL: str = Field(
        default="gpt-4o-mini", description="Default OpenAI model name"
    )

    # Google Gemini API Configuration
    GEMINI_API_KEY: str = Field(default="", description="Google Gemini API Key")
    GEMINI_DEFAULT_MODEL: str = Field(
        default="gemini-3.8-flash", description="Default Google Gemini model name"
    )

    # OpenRouter API Configuration
    OPENROUTER_API_KEY: str = Field(default="", description="OpenRouter API Key")
    OPENROUTER_BASE_URL: str = Field(
        default=OPENROUTER_DEFAULT_BASE_URL, description="OpenRouter base API URL"
    )
    OPENROUTER_DEFAULT_MODEL: str = Field(
        default="meta-llama/llama-3.3-70b-instruct",
        description="Default OpenRouter model name",
    )

    # NVIDIA NIM API Configuration
    NVIDIA_API_KEY: str = Field(default="", description="NVIDIA NIM API Key")
    NVIDIA_NIM_BASE_URL: str = Field(
        default=NVIDIA_NIM_DEFAULT_BASE_URL, description="NVIDIA NIM base API URL"
    )
    NVIDIA_NIM_DEFAULT_MODEL: str = Field(
        default="meta/llama-3.3-70b-instruct",
        description="Default NVIDIA NIM model name",
    )

    # Anthropic Claude API Configuration
    ANTHROPIC_API_KEY: str = Field(default="", description="Anthropic Claude API Key")
    ANTHROPIC_DEFAULT_MODEL: str = Field(
        default="claude-sonnet-5-5",
        description="Default Anthropic Claude model name",
    )

    @field_validator("APP_TIMEZONE")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown time zone '{value}'") from exc
        return value

    @model_validator(mode="after")
    def _no_fake_model_in_production(self) -> "Settings":
        if self.ENVIRONMENT == "production" and self.LLM_PROVIDER == "fake":
            raise ValueError("LLM_PROVIDER=fake is for tests and local runs, not production")
        return self

    @model_validator(mode="after")
    def _no_fixture_sites_in_production(self) -> "Settings":
        if self.ENVIRONMENT in ("production", "staging") and self.BROWSER_FIXTURES:
            raise ValueError(
                "BROWSER_FIXTURES sends test names to a local server; development only"
            )
        return self

    @property
    def is_whatsapp_configured(self) -> bool:
        """Check if essential WhatsApp Cloud API credentials are provided."""
        return bool(self.META_ACCESS_TOKEN and self.WHATSAPP_PHONE_NUMBER_ID)

    @property
    def is_openai_configured(self) -> bool:
        """Check if OpenAI API key is provided."""
        return bool(self.OPENAI_API_KEY)

    @property
    def is_gemini_configured(self) -> bool:
        """Check if Google Gemini API key is provided."""
        return bool(self.GEMINI_API_KEY)

    @property
    def is_openrouter_configured(self) -> bool:
        """Check if OpenRouter API key is provided."""
        return bool(self.OPENROUTER_API_KEY)

    @property
    def is_nvidia_nim_configured(self) -> bool:
        """Check if NVIDIA NIM API key is provided."""
        return bool(self.NVIDIA_API_KEY)

    @property
    def is_anthropic_configured(self) -> bool:
        """Check if Anthropic API key is provided."""
        return bool(self.ANTHROPIC_API_KEY)

    @property
    def whatsapp_messages_endpoint(self) -> str:
        """Construct the dynamic WhatsApp Graph API messages endpoint."""
        version = self.META_GRAPH_API_VERSION.strip("/")
        phone_id = self.WHATSAPP_PHONE_NUMBER_ID.strip()
        base = self.META_GRAPH_BASE_URL.rstrip("/")
        return f"{base}/{version}/{phone_id}/messages"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached singleton instance of application Settings."""
    return Settings()
