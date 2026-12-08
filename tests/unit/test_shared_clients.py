"""Clients are built once and the shared HTTP client survives use (U11), log files (U14)."""

import logging
from pathlib import Path

import httpx
import pytest

from app.bootstrap import build_services, close_services
from app.core.config import Settings
from app.core.logging import setup_logging
from app.integrations.whatsapp_client import WhatsAppClient

SENT = {"messaging_product": "whatsapp", "messages": [{"id": "wamid.SHARED"}]}


async def test_two_sends_share_one_open_client(mock_settings: Settings) -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=SENT)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client = WhatsAppClient(mock_settings, client=http)
    first = await client.send_text_message("15551234567", "one")
    second = await client.send_text_message("15551234567", "two")
    assert await client.check_connection() is True

    assert first.message_id == second.message_id == "wamid.SHARED"
    assert len(calls) == 3
    assert not http.is_closed
    await http.aclose()


async def test_services_share_one_http_client_and_close_it(mock_settings: Settings) -> None:
    services = build_services(mock_settings)
    assert services.whatsapp.client._http is services.http
    await close_services(services)
    assert services.http.is_closed


@pytest.fixture
def restore_logging():
    root = logging.getLogger()
    saved_handlers, saved_level = root.handlers[:], root.level
    yield
    for handler in root.handlers:
        handler.close()
    root.handlers[:] = saved_handlers
    root.setLevel(saved_level)


def test_log_file_is_written_and_redacted(tmp_path: Path, restore_logging: None) -> None:
    log_dir = tmp_path / "logs"
    setup_logging(level="INFO", log_dir=str(log_dir), file_name="test.log")
    secret = "sk-proj-" + "a" * 30
    logging.getLogger("test").info("calling with key %s and Bearer abcdefghijklmnop", secret)
    for handler in logging.getLogger().handlers:
        handler.flush()

    text = (log_dir / "test.log").read_text(encoding="utf-8")
    assert "calling with key" in text
    assert secret not in text and "abcdefghijklmnop" not in text
    assert "[REDACTED_KEY]" in text and "Bearer [REDACTED]" in text
