"""A stand-in web server on a local port, for tests of the page fetcher.

Pages are added by path; it can also redirect, stream a huge body, or answer slowly,
and it keeps the path and headers of every request it got. The fetcher only opens
links on ports 80 and 443, so ``FakeWeb.client()`` gives an httpx client whose
transport sends what is aimed at ``127.0.0.1:80`` to this server's real port. The
fetcher's own checks (resolution, pinning, the Host header) are left untouched.

``fake_resolver`` stands in for DNS: a fixed table from host names to addresses.
"""

import socket
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Self

import httpx

from app.web.fetch import Resolver

CHUNK = 64 * 1024


@dataclass(frozen=True)
class _Route:
    body: bytes = b""
    content_type: str = "text/html; charset=utf-8"
    status: int = 200
    headers: dict[str, str] = field(default_factory=lambda: {})
    delay_s: float = 0.0
    huge_size: int | None = None


@dataclass(frozen=True)
class SeenRequest:
    path: str
    headers: dict[str, str]  # names lower-cased


class FakeWeb:
    def __init__(self) -> None:
        self.requests: list[SeenRequest] = []
        self.sent_bytes: dict[str, int] = {}
        self._routes: dict[str, _Route] = {}
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        # A short poll interval keeps shutdown (and so each test's teardown) quick.
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )

    @property
    def port(self) -> int:
        return self._server.server_address[1]

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def add(
        self,
        path: str,
        body: bytes | str,
        *,
        content_type: str = "text/html; charset=utf-8",
        status: int = 200,
        headers: dict[str, str] | None = None,
        delay_s: float = 0.0,
    ) -> None:
        raw = body.encode("utf-8") if isinstance(body, str) else body
        self._routes[path] = _Route(raw, content_type, status, dict(headers or {}), delay_s)

    def redirect(self, path: str, location: str, status: int = 302) -> None:
        self._routes[path] = _Route(status=status, headers={"Location": location})

    def huge(self, path: str, size_bytes: int) -> None:
        """A page that streams ``size_bytes`` bytes without announcing its length."""
        self._routes[path] = _Route(huge_size=size_bytes)

    def client(self) -> httpx.AsyncClient:
        """An httpx client that reaches this server when a request is aimed at 127.0.0.1:80."""
        return httpx.AsyncClient(transport=_ToLocalPort(self.port))

    def __enter__(self) -> Self:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def _record(self, path: str, headers: dict[str, str]) -> _Route | None:
        with self._lock:
            self.requests.append(SeenRequest(path, headers))
        return self._routes.get(path)

    def _count_sent(self, path: str, size: int) -> None:
        with self._lock:
            self.sent_bytes[path] = self.sent_bytes.get(path, 0) + size

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        web = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                path = self.path.split("?", 1)[0]
                headers = {name.lower(): value for name, value in self.headers.items()}
                route = web._record(path, headers)
                try:
                    if route is None:
                        self._answer(_Route(b"not found", "text/plain", 404))
                    elif route.huge_size is not None:
                        self._stream(path, route.huge_size)
                    else:
                        time.sleep(route.delay_s)
                        self._answer(route)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass  # the fetcher hung up early, as it should for huge or slow pages

            def _answer(self, route: _Route) -> None:
                self.send_response(route.status)
                if route.content_type:
                    self.send_header("Content-Type", route.content_type)
                for name, value in route.headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(route.body)))
                self.end_headers()
                self.wfile.write(route.body)

            def _stream(self, path: str, size: int) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()  # no Content-Length: the body runs until we close
                left = size
                while left > 0:
                    piece = min(CHUNK, left)
                    self.wfile.write(b"a" * piece)
                    web._count_sent(path, piece)
                    left -= piece

            def log_message(self, format: str, *args: object) -> None:
                pass  # keep the test output quiet

        return Handler


class _ToLocalPort(httpx.AsyncBaseTransport):
    """Sends requests for 127.0.0.1 on port 80 to the stand-in server's port instead."""

    def __init__(self, port: int) -> None:
        self._port = port
        self._inner = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "127.0.0.1" and request.url.port in (None, 80):
            request.url = request.url.copy_with(port=self._port)
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


def fake_resolver(mapping: dict[str, list[str]]) -> Resolver:
    """A resolver that answers from a fixed table; an unknown name fails like real DNS."""

    async def resolve(host: str, port: int) -> list[str]:
        try:
            return list(mapping[host])
        except KeyError:
            raise socket.gaierror(socket.EAI_NONAME, "name not known") from None

    return resolve
