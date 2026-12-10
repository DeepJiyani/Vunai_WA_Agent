"""A stand-in for Meta's Graph API on a local port, for tests that run real HTTP.

It accepts every post to ``/<version>/<phone-number-id>/messages``, answers a text
with a fresh message ID like Meta does, and keeps what it was sent.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Self

MESSAGE_TYPES = frozenset({"text", "interactive", "template"})


class FakeMeta:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    @property
    def texts(self) -> list[dict[str, Any]]:
        """The text messages it accepted, in order; each has the ``id`` it answered with."""
        with self._lock:
            return [r for r in self.requests if r.get("type") == "text"]

    @property
    def messages(self) -> list[dict[str, Any]]:
        """Every message it accepted (text, interactive, template), in order."""
        with self._lock:
            return [r for r in self.requests if r.get("type") in MESSAGE_TYPES]

    @property
    def read_marks(self) -> list[dict[str, Any]]:
        with self._lock:
            return [r for r in self.requests if r.get("status") == "read"]

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def _record(self, body: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if body.get("type") not in MESSAGE_TYPES:  # a read mark
                self.requests.append(body)
                return {"success": True}
            sent = sum(1 for r in self.requests if r.get("type") in MESSAGE_TYPES)
            message_id = f"wamid.META{sent + 1}"
            self.requests.append({**body, "id": message_id})
        return {
            "messaging_product": "whatsapp",
            "contacts": [{"input": body.get("to"), "wa_id": body.get("to")}],
            "messages": [{"id": message_id}],
        }

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        meta = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", 0))
                answer = json.dumps(meta._record(json.loads(self.rfile.read(length)))).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, format: str, *args: object) -> None:
                pass  # keep the test output quiet

        return Handler
