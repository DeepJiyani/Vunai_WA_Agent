"""Configuration checks run when the API or the worker starts.

They live here, not in Settings, so developer tools (chat CLI, evals) keep
working without Meta keys or a database.
"""

from app.core.config import Settings

MIN_ADMIN_KEY_LENGTH = 32
MIN_HASH_KEY_LENGTH = 32


class ConfigError(Exception):
    """The configuration is not safe or complete enough to start."""


def config_problems(settings: Settings) -> list[str]:
    """Every problem found; empty when the process may start."""
    if settings.ENVIRONMENT == "testing":
        return []
    problems = []
    if not settings.WHATSAPP_APP_SECRET:
        problems.append("WHATSAPP_APP_SECRET is required: webhook signatures cannot be checked")
    if not settings.WHATSAPP_VERIFY_TOKEN:
        problems.append("WHATSAPP_VERIFY_TOKEN is required for Meta's webhook handshake")
    if not settings.DATABASE_URL:
        problems.append("DATABASE_URL is required. Run: python -m scripts.init_env")
    if settings.ADMIN_API_KEY and len(settings.ADMIN_API_KEY) < MIN_ADMIN_KEY_LENGTH:
        problems.append(f"ADMIN_API_KEY must be at least {MIN_ADMIN_KEY_LENGTH} characters")
    return problems


def check_startup_config(settings: Settings) -> None:
    """Raise ConfigError listing every problem at once."""
    problems = config_problems(settings)
    if problems:
        raise ConfigError("Cannot start:\n- " + "\n- ".join(problems))


def worker_config_problems(settings: Settings) -> list[str]:
    """The API's checks, plus what only the worker needs: a model and a way to send."""
    problems = config_problems(settings)
    if settings.ENVIRONMENT == "testing":
        return problems
    if settings.LLM_PROVIDER == "gemini" and not settings.GEMINI_API_KEY:
        problems.append("GEMINI_API_KEY is required (or LLM_PROVIDER=fake for a local run)")
    if len(settings.DATA_HASH_KEY) < MIN_HASH_KEY_LENGTH:
        problems.append(
            f"DATA_HASH_KEY is required ({MIN_HASH_KEY_LENGTH} characters or more): a user "
            "who asks for deletion leaves a keyed hash of their number. "
            "Run: python -m scripts.init_env"
        )
    if not settings.WHATSAPP_DRY_RUN and not settings.is_whatsapp_configured:
        problems.append(
            "META_ACCESS_TOKEN and WHATSAPP_PHONE_NUMBER_ID are required to send replies "
            "(or WHATSAPP_DRY_RUN=true for a local run)"
        )
    return problems


def check_worker_config(settings: Settings) -> None:
    """Raise ConfigError listing every problem at once."""
    problems = worker_config_problems(settings)
    if problems:
        raise ConfigError("Cannot start:\n- " + "\n- ".join(problems))
