"""New settings (U1) and the startup configuration guard (U2)."""

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.startup_checks import ConfigError, check_startup_config, config_problems

GOOD = {
    "ENVIRONMENT": "development",
    "WHATSAPP_APP_SECRET": "secret",
    "WHATSAPP_VERIFY_TOKEN": "verify",
    "DATABASE_URL": "postgresql://u:p@127.0.0.1:5432/wa_agent",
    "ADMIN_API_KEY": "k" * 32,
}


def settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **{**GOOD, **overrides})  # type: ignore[arg-type]


def test_new_settings_defaults() -> None:
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.APP_TIMEZONE == "Asia/Kolkata"
    assert s.LLM_PROVIDER == "gemini"
    for role in (s.AGENT_MODEL, s.UTILITY_MODEL, s.FIREWALL_MODEL, s.BROWSER_MODEL):
        assert role == "gemini-3.5-flash-lite"
    assert s.DOCS_ENABLED is False
    assert s.ADMIN_API_KEY == ""


def test_model_roles_are_separate_settings() -> None:
    s = settings(AGENT_MODEL="model-a", BROWSER_MODEL="model-b")
    assert (s.AGENT_MODEL, s.UTILITY_MODEL, s.BROWSER_MODEL) == (
        "model-a",
        "gemini-3.5-flash-lite",
        "model-b",
    )


def test_unknown_timezone_is_rejected() -> None:
    with pytest.raises(ValidationError, match="unknown time zone"):
        settings(APP_TIMEZONE="Mars/Olympus")


def test_complete_config_passes() -> None:
    check_startup_config(settings())


def test_admin_key_may_be_empty() -> None:
    check_startup_config(settings(ADMIN_API_KEY=""))


@pytest.mark.parametrize(
    ("override", "expected"),
    [
        ({"WHATSAPP_APP_SECRET": ""}, "WHATSAPP_APP_SECRET"),
        ({"WHATSAPP_VERIFY_TOKEN": ""}, "WHATSAPP_VERIFY_TOKEN"),
        ({"DATABASE_URL": ""}, "DATABASE_URL"),
        ({"ADMIN_API_KEY": "short"}, "ADMIN_API_KEY"),
    ],
)
def test_each_problem_is_reported(override: dict[str, str], expected: str) -> None:
    problems = config_problems(settings(**override))
    assert len(problems) == 1 and expected in problems[0]


def test_all_problems_are_listed_together() -> None:
    bad = settings(WHATSAPP_APP_SECRET="", DATABASE_URL="", ADMIN_API_KEY="short")
    with pytest.raises(ConfigError) as info:
        check_startup_config(bad)
    message = str(info.value)
    assert all(name in message for name in ("WHATSAPP_APP_SECRET", "DATABASE_URL", "ADMIN_API_KEY"))


def test_testing_environment_skips_the_checks() -> None:
    check_startup_config(settings(ENVIRONMENT="testing", WHATSAPP_APP_SECRET="", DATABASE_URL=""))
