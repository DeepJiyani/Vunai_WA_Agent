"""The worker process starts, answers a message and stops cleanly; it refuses to start
when it should not (D7 at startup)."""

import asyncio
import logging
import uuid

import asyncpg
import pytest

from app import worker_main
from app.core.config import Settings
from app.core.startup_checks import (
    ConfigError,
    check_worker_config,
    config_problems,
    worker_config_problems,
)
from app.db.migrate import MigrationError
from app.worker.wakeup import AnotherWorkerRunning
from tests.db.conftest import search_path
from tests.db.helpers import active_user, value
from tests.support.chat import incoming, until

PHONE = "919800000001"


@pytest.fixture
def worker_settings(
    monkeypatch: pytest.MonkeyPatch, db: asyncpg.Connection, test_dsn: str, schema_name: str
) -> Settings:
    """A local-run configuration on the test's own schema: fake model, nothing sent."""
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        ENVIRONMENT="testing",
        DATABASE_URL=f"{test_dsn}?search_path={search_path(schema_name)}",
        LLM_PROVIDER="fake",
        WHATSAPP_DRY_RUN=True,
        CHAT_QUIET_SECONDS=0,
    )
    monkeypatch.setattr(worker_main, "get_settings", lambda: settings)
    monkeypatch.setattr(worker_main, "setup_logging", lambda **_: None)
    return settings


def host() -> str:
    return f"test-{uuid.uuid4().hex[:8]}"


async def test_worker_answers_a_message_and_stops(
    worker_settings: Settings,
    db: asyncpg.Connection,
    worker_pool: asyncpg.Pool,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    await active_user(db, PHONE)
    await incoming(worker_pool, PHONE, "kem cho")
    stop = asyncio.Event()

    async def replied() -> bool:
        return await value(db, "SELECT count(*) FROM outbound_messages WHERE status = 'sent'") == 1

    with caplog.at_level(logging.INFO):
        task = asyncio.create_task(worker_main.run(stop, host=host()))
        try:
            await until(replied, timeout=20)
        finally:
            stop.set()
            await asyncio.wait_for(task, timeout=10)

    assert "worker ready (model fake, dry run" in caplog.text and "worker stopped" in caplog.text
    assert "[dry run] to ...0001: Fake reply 1 to: kem cho" in capsys.readouterr().out
    assert "kem cho" not in caplog.text  # message text is never logged
    assert await value(db, "SELECT count(*) FROM jobs WHERE kind = 'housekeeping'") == 2
    assert await value(db, "SELECT count(*) FROM conversations WHERE lock_owner IS NOT NULL") == 0


async def test_a_second_worker_on_the_same_pc_refuses_to_start(worker_settings: Settings) -> None:
    name, stop = host(), asyncio.Event()
    first = asyncio.create_task(worker_main.run(stop, host=name))
    try:
        await asyncio.sleep(1.0)
        with pytest.raises(AnotherWorkerRunning):
            await asyncio.wait_for(worker_main.run(asyncio.Event(), host=name), timeout=10)
    finally:
        stop.set()
        await asyncio.wait_for(first, timeout=10)


async def test_worker_refuses_to_start_with_pending_migrations(
    worker_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def pending(conn: object) -> None:
        raise MigrationError("Pending migrations: 999_future")

    monkeypatch.setattr(worker_main, "assert_schema_current", pending)
    with pytest.raises(MigrationError):
        await worker_main.run(asyncio.Event())


def test_the_worker_needs_a_model_and_a_way_to_send() -> None:
    def settings(**extra: object) -> Settings:
        return Settings(
            _env_file=None,  # type: ignore[call-arg]
            ENVIRONMENT="development",
            WHATSAPP_APP_SECRET="s",
            WHATSAPP_VERIFY_TOKEN="v",
            DATABASE_URL="postgresql://x/y",
            **{"DATA_HASH_KEY": "k" * 32, **extra},  # type: ignore[arg-type]
        )

    problems = worker_config_problems(settings())
    assert len(problems) == 2 and "GEMINI_API_KEY" in problems[0] and "META_ACCESS" in problems[1]
    assert worker_config_problems(settings(LLM_PROVIDER="fake", WHATSAPP_DRY_RUN=True)) == []


def test_the_worker_refuses_to_start_without_the_data_hash_key() -> None:
    def settings(key: str) -> Settings:
        return Settings(
            _env_file=None,  # type: ignore[call-arg]
            ENVIRONMENT="development",
            WHATSAPP_APP_SECRET="s",
            WHATSAPP_VERIFY_TOKEN="v",
            DATABASE_URL="postgresql://x/y",
            LLM_PROVIDER="fake",
            WHATSAPP_DRY_RUN=True,
            DATA_HASH_KEY=key,
        )

    for missing in ("", "too-short"):
        problems = worker_config_problems(settings(missing))
        assert len(problems) == 1 and "DATA_HASH_KEY" in problems[0]
        assert "init_env" in problems[0]
    with pytest.raises(ConfigError, match="DATA_HASH_KEY"):
        check_worker_config(settings(""))
    assert config_problems(settings("")) == []  # the API does not need the key


def test_crash_points_are_for_development_only(monkeypatch: pytest.MonkeyPatch) -> None:
    production = Settings(_env_file=None, ENVIRONMENT="production")  # type: ignore[call-arg]
    monkeypatch.setattr(worker_main, "get_settings", lambda: production)
    with pytest.raises(SystemExit, match="development only"):
        worker_main.main(["--crash-at", "after_llm"])
