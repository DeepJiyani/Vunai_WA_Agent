"""Local test websites for the browser (Phase 8).

Every site lives in ``tests/fixtures/sites/<name>/`` and is reached as
``http://<name>.fixture.test/``: the browser's network guard sends ``*.fixture.test``
to this server, which picks the folder by the Host header. Pages are static HTML with a
little JavaScript; query strings are read by the page itself.

The server never accepts a form: any POST is recorded in ``posts`` and answered 405,
so a test can prove that nothing was ever sent.
"""

import mimetypes
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

SITES = Path(__file__).resolve().parent.parent / "fixtures" / "sites"
SLOW_SECONDS = 3.0


@dataclass
class FixtureServer:
    root: Path = SITES
    posts: list[str] = field(default_factory=list)
    requests: list[str] = field(default_factory=list)
    _server: ThreadingHTTPServer | None = None

    @property
    def port(self) -> int:
        assert self._server is not None
        return int(self._server.server_address[1])

    @property
    def fixtures(self) -> dict[str, tuple[str, int]]:
        """The table for ``NetFilter(fixtures=...)``."""
        return {"*": ("127.0.0.1", self.port)}

    def start(self) -> "FixtureServer":
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                host = (self.headers.get("Host") or "").split(":")[0].lower()
                server.requests.append(f"{host}{self.path}")
                body, kind, status = server.page(host, self.path)
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                host = (self.headers.get("Host") or "").split(":")[0].lower()
                server.posts.append(f"{host}{self.path}")
                self.send_response(405)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args: object) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()

    def page(self, host: str, path: str) -> tuple[bytes, str, int]:
        name = host.removesuffix(".fixture.test")
        site = (self.root / name).resolve()
        if not name or not site.is_dir() or site.parent != self.root.resolve():
            return b"<h1>No such site</h1>", "text/html; charset=utf-8", 404
        route = urlsplit(path).path.lstrip("/") or "index.html"
        if "." not in Path(route).name:
            route += ".html"
        file = (site / route).resolve()
        if site not in file.parents or not file.is_file():
            return b"<h1>Not found</h1>", "text/html; charset=utf-8", 404
        if file.name.startswith("slow"):
            time.sleep(SLOW_SECONDS)
        kind = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        if kind.startswith("text/") or kind.endswith("javascript"):
            kind += "; charset=utf-8"
        return file.read_bytes(), kind, 200
