"""WhatsAppClient.send_text outcomes, mark_read and dry run (U6, U10)."""

import json
from collections.abc import Callable

import httpx
import pytest

from app.core.config import Settings
from app.integrations.whatsapp_client import (
    Accepted,
    Doubtful,
    NotSent,
    Rejected,
    WhatsAppClient,
)
from app.messaging.content import Button, Content, Template, template_param

Handler = Callable[[httpx.Request], httpx.Response]
REF = "ob:7:1:abcd1234"


def client_for(settings: Settings, handler: Handler) -> WhatsAppClient:
    return WhatsAppClient(settings, httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def meta_error(status: int, code: int) -> httpx.Response:
    error = {"message": "Meta says no", "code": code, "fbtrace_id": "T1"}
    return httpx.Response(status, json={"error": error})


def raising(exc: Exception) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc

    return handler


async def test_accepted_send_carries_our_reference(mock_settings: Settings) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"messages": [{"id": "wamid.OUT1"}]})

    outcome = await client_for(mock_settings, handler).send_text("919800000001", "kem cho", ref=REF)

    assert outcome == Accepted("wamid.OUT1")
    body = json.loads(seen[0].content)
    assert body["to"] == "919800000001" and body["text"]["body"] == "kem cho"
    assert body["biz_opaque_callback_data"] == REF
    assert seen[0].headers["Authorization"].startswith("Bearer ")


async def test_a_2xx_without_a_message_id_still_counts_as_accepted(mock_settings: Settings) -> None:
    client = client_for(mock_settings, lambda request: httpx.Response(200, json={}))
    assert await client.send_text("919800000001", "hi") == Accepted(None)


@pytest.mark.parametrize(
    "error",
    [httpx.ConnectError("refused"), httpx.ConnectTimeout("slow"), httpx.PoolTimeout("busy")],
)
async def test_no_connection_means_not_sent(mock_settings: Settings, error: Exception) -> None:
    outcome = await client_for(mock_settings, raising(error)).send_text("919800000001", "hi")
    assert isinstance(outcome, NotSent)


@pytest.mark.parametrize(
    "error", [httpx.ReadTimeout("slow"), httpx.ReadError("reset"), httpx.RemoteProtocolError("x")]
)
async def test_no_answer_after_sending_is_doubtful(
    mock_settings: Settings, error: Exception
) -> None:
    outcome = await client_for(mock_settings, raising(error)).send_text("919800000001", "hi")
    assert isinstance(outcome, Doubtful)


@pytest.mark.parametrize(
    "response",
    [meta_error(429, 130429), meta_error(400, 131056), meta_error(400, 4), meta_error(401, 190)],
)
async def test_rate_limits_and_bad_tokens_mean_not_sent(
    mock_settings: Settings, response: httpx.Response
) -> None:
    outcome = await client_for(mock_settings, lambda request: response).send_text("9198", "hi")
    assert isinstance(outcome, NotSent)


async def test_server_errors_are_doubtful(mock_settings: Settings) -> None:
    client = client_for(mock_settings, lambda request: httpx.Response(503, text="busy"))
    assert isinstance(await client.send_text("9198", "hi"), Doubtful)


async def test_other_refusals_are_rejected_with_their_code(mock_settings: Settings) -> None:
    client = client_for(mock_settings, lambda request: meta_error(400, 131047))
    outcome = await client.send_text("9198", "hi")
    assert isinstance(outcome, Rejected) and outcome.code == 131047
    assert outcome.detail == {
        "http_status": 400,
        "code": 131047,
        "message": "Meta says no",
        "fbtrace_id": "T1",
    }


async def test_unconfigured_whatsapp_is_not_sent(unconfigured_settings: Settings) -> None:
    client = client_for(unconfigured_settings, raising(AssertionError("must not call Meta")))
    assert isinstance(await client.send_text("9198", "hi"), NotSent)


async def test_mark_read_asks_for_the_typing_indicator(mock_settings: Settings) -> None:
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"success": True})

    client = client_for(mock_settings, handler)
    assert await client.mark_read("wamid.IN1") is True
    assert await client.mark_read("wamid.IN2", typing=False) is True
    assert seen[0] == {
        "messaging_product": "whatsapp",
        "status": "read",
        "message_id": "wamid.IN1",
        "typing_indicator": {"type": "text"},
    }
    assert "typing_indicator" not in seen[1]


async def test_mark_read_never_raises(mock_settings: Settings) -> None:
    failing = client_for(mock_settings, raising(httpx.ReadTimeout("slow")))
    refused = client_for(mock_settings, lambda request: meta_error(400, 100))
    assert await failing.mark_read("wamid.IN1") is False
    assert await refused.mark_read("wamid.IN1") is False


async def test_dry_run_prints_and_sends_nothing(
    mock_settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = mock_settings.model_copy(update={"WHATSAPP_DRY_RUN": True})
    client = client_for(settings, raising(AssertionError("must not call Meta")))

    first = await client.send_text("919800000812", "kem cho", ref="ob:1:1:aaaa")
    second = await client.send_text("919800000812", "kem cho", ref="ob:1:2:aaaa")
    unnamed = await client.send_text("919800000812", "hi")

    assert first == Accepted("dry:ob:1:1:aaaa") and second == Accepted("dry:ob:1:2:aaaa")
    assert isinstance(unnamed, Accepted) and unnamed.wa_message_id not in (None, "dry:")
    assert await client.mark_read("wamid.IN1") is False
    out = capsys.readouterr().out
    assert "[dry run] to ...0812: kem cho" in out and "919800000812" not in out


def test_graph_address_is_a_setting() -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        META_GRAPH_BASE_URL="http://127.0.0.1:9911/",
        META_GRAPH_API_VERSION="v22.0",
        WHATSAPP_PHONE_NUMBER_ID="123",
    )
    assert settings.whatsapp_messages_endpoint == "http://127.0.0.1:9911/v22.0/123/messages"


# --- buttons and templates (Phase 4, U2) ---------------------------------------------


def recording(seen: list[dict]) -> Handler:  # type: ignore[type-arg]
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"messages": [{"id": "wamid.OUT9"}]})

    return handler


async def test_a_text_with_reply_buttons(mock_settings: Settings) -> None:
    seen: list[dict] = []  # type: ignore[type-arg]
    buttons = [Button("rem:5:done", "Done"), Button("rem:5:s10", "Snooze 10 min")]
    client = client_for(mock_settings, recording(seen))
    assert await client.send_buttons("919800000001", "Reminder: call", buttons, ref=REF) == (
        Accepted("wamid.OUT9")
    )
    body = seen[0]
    assert body["type"] == "interactive" and body["biz_opaque_callback_data"] == REF
    interactive = body["interactive"]
    assert interactive["type"] == "button"
    assert interactive["body"] == {"text": "Reminder: call"}
    assert interactive["action"]["buttons"] == [
        {"type": "reply", "reply": {"id": "rem:5:done", "title": "Done"}},
        {"type": "reply", "reply": {"id": "rem:5:s10", "title": "Snooze 10 min"}},
    ]


async def test_a_template_with_a_parameter_and_quick_replies(mock_settings: Settings) -> None:
    seen: list[dict] = []  # type: ignore[type-arg]
    template = Template("reminder_check_v1", "gu", ("Call mummy",), ("chk:5:yes", "chk:5:no"))
    await client_for(mock_settings, recording(seen)).send_template("9198", template, ref=REF)
    sent = seen[0]["template"]
    assert seen[0]["type"] == "template"
    assert sent["name"] == "reminder_check_v1" and sent["language"] == {"code": "gu"}
    assert sent["components"] == [
        {"type": "body", "parameters": [{"type": "text", "text": "Call mummy"}]},
        {
            "type": "button",
            "sub_type": "quick_reply",
            "index": "0",
            "parameters": [{"type": "payload", "payload": "chk:5:yes"}],
        },
        {
            "type": "button",
            "sub_type": "quick_reply",
            "index": "1",
            "parameters": [{"type": "payload", "payload": "chk:5:no"}],
        },
    ]


async def test_a_refused_template_is_rejected_like_text(mock_settings: Settings) -> None:
    client = client_for(mock_settings, lambda request: meta_error(400, 131042))
    outcome = await client.send_template("9198", Template("reminder_v1", "en", ("x",)))
    assert isinstance(outcome, Rejected) and outcome.code == 131042


def test_a_template_parameter_is_one_short_line() -> None:
    assert template_param("Call\n\nthe   doctor\tnow ") == "Call the doctor now"
    long = template_param("x" * 300)
    assert len(long) == 200 and long.endswith("…")


def test_button_and_content_limits() -> None:
    with pytest.raises(ValueError):
        Button("id", "A title much longer than twenty")
    with pytest.raises(ValueError):
        Content(buttons=tuple(Button(f"b{n}", "t") for n in range(4)))
    content = Content(
        buttons=(Button("rem:1:done", "Done"),),
        template=Template("reminder_v1", "hi", ("दवा",), ()),
    )
    assert Content.from_json(content.to_json()) == content
    assert Content.from_json(None) == Content()
