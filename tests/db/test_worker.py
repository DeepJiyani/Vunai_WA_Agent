"""The Phase 0 worker starts, reports ready and stops cleanly (D7 at startup)."""

import asyncio
import logging

import pytest

from app import worker_main
from app.core.config import Settings
from app.db.migrate import MigrationError


@pytest.fixture
def worker_settings(monkeypatch: pytest.MonkeyPatch, test_dsn: str) -> Settings:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        ENVIRONMENT="testing",
        DATABASE_URL=test_dsn,
    )
    monkeypatch.setattr(worker_main, "get_settings", lambda: settings)
    monkeypatch.setattr(worker_main, "setup_logging", lambda **_: None)
    return settings


async def test_worker_reports_ready_and_stops(
    worker_settings: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(worker_main, "assert_schema_current", _no_pending)
    stop = asyncio.Event()
    with caplog.at_level(logging.INFO, logger="app.worker"):
        task = asyncio.create_task(worker_main.run(stop))
        for _ in range(50):
            if "worker ready" in caplog.text:
                break
            await asyncio.sleep(0.05)
        stop.set()
        await asyncio.wait_for(task, timeout=5)
    assert "worker ready" in caplog.text
    assert "worker stopped" in caplog.text


async def test_worker_refuses_to_start_with_pending_migrations(
    worker_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def pending(conn: object) -> None:
        raise MigrationError("Pending migrations: 999_future")

    monkeypatch.setattr(worker_main, "assert_schema_current", pending)
    with pytest.raises(MigrationError):
        await worker_main.run(asyncio.Event())


async def _no_pending(conn: object) -> None:
    return None
