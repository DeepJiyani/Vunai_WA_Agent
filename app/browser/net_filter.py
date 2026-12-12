"""The browser's network guard (Phase 8): a small forward proxy in the worker process.

Chromium is started with this proxy for every request, loopback included
(``--proxy-bypass-list=<-loopback>``) and with QUIC and non-proxied WebRTC turned off,
so images, scripts, API calls and WebSockets all pass here. For each connection the
proxy:

- allows port 443 for ``CONNECT`` (HTTPS and secure WebSockets) and port 80 for plain
  HTTP, nothing else;
- resolves the host once and refuses it unless every address is public
  (``is_public_ip``, the same rule as page fetch);
- connects to the address it checked, so a DNS answer cannot change in between.

In tests (``fixtures``) host names under ``fixture.test`` go to the local fixture
server instead; nothing else on this machine is reachable.

It does not look inside HTTPS. Which pages a run may open is checked in the browser
(``actions.py``), not here.
"""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

from app.core.logging import get_logger
from app.web.addresses import ip_literal, is_public_ip
from app.web.fetch import system_resolver

logger = get_logger("browser.net")

Resolver = Callable[[str, int], Awaitable[list[str]]]

FIXTURE_SUFFIX = ".fixture.test"
MAX_HEAD_BYTES = 16_384
CONNECT_TIMEOUT_S = 10.0
IDLE_TIMEOUT_S = 60.0
CHUNK = 65_536
MAX_REFUSALS_KEPT = 50

_DROPPED_HEADERS = {"proxy-connection", "proxy-authorization", "connection", "keep-alive"}


@dataclass(frozen=True)
class Refusal:
    host: str
    reason: str  # "port", "not_public", "dns_failed", "bad_request", "connect_failed"


class _Refused(Exception):
    def __init__(self, host: str, reason: str) -> None:
        super().__init__(reason)
        self.refusal = Refusal(host, reason)


class NetFilter:
    """One proxy per browser. ``start`` returns the port it listens on (127.0.0.1)."""

    def __init__(
        self,
        *,
        resolver: Resolver = system_resolver,
        ip_allowed: Callable[[str], bool] = is_public_ip,
        fixtures: Mapping[str, tuple[str, int]] | None = None,
    ) -> None:
        self._resolver = resolver
        self._ip_allowed = ip_allowed
        self._fixtures = dict(fixtures or {})
        self._server: asyncio.Server | None = None
        self._open: set[asyncio.Task[None]] = set()
        self.refusals: list[Refusal] = []

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        return int(self._server.sockets[0].getsockname()[1])

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
        for task in list(self._open):
            task.cancel()
        await asyncio.gather(*self._open, return_exceptions=True)

    def chromium_args(self, port: int) -> list[str]:
        """Launch arguments that send every request of the browser through this proxy."""
        return [
            f"--proxy-server=http://127.0.0.1:{port}",
            "--proxy-bypass-list=<-loopback>",
            "--disable-quic",
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            "--webrtc-ip-handling-policy=disable_non_proxied_udp",
        ]

    # --- one connection -------------------------------------------------------------

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._open.add(task)
        try:
            await self._serve(reader, writer)
        except _Refused as refused:
            self._note(refused.refusal)
            await _answer(writer, 403)
        except (TimeoutError, ConnectionError, asyncio.IncompleteReadError):
            pass
        except Exception:
            logger.exception("Browser proxy connection failed")
        finally:
            _close(writer)
            if task is not None:
                self._open.discard(task)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await asyncio.wait_for(_read_head(reader), IDLE_TIMEOUT_S)
        lines = head.decode("latin-1").split("\r\n")
        try:
            method, target, version = lines[0].split(" ", 2)
        except ValueError:
            raise _Refused("", "bad_request") from None
        if method.upper() == "CONNECT":
            host, port = _split_host_port(target)
            if port != 443:
                raise _Refused(host, "port")
            upstream_r, upstream_w = await self._connect(host, port)
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
            await _pipe(reader, writer, upstream_r, upstream_w)
            return
        parts = urlsplit(target)
        host = (parts.hostname or "").lower()
        if parts.scheme != "http" or not host:
            raise _Refused(host, "bad_request")
        port = parts.port or 80
        if port != 80:
            raise _Refused(host, "port")
        upstream_r, upstream_w = await self._connect(host, port)
        path = urlunsplit(("", "", parts.path or "/", parts.query, ""))
        upstream_w.write(_origin_head(method, path, version, lines[1:]))
        await upstream_w.drain()
        await _pipe(reader, writer, upstream_r, upstream_w)

    async def _connect(
        self, host: str, port: int
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        address, real_port = await self._address(host, port)
        try:
            return await asyncio.wait_for(
                asyncio.open_connection(address, real_port), CONNECT_TIMEOUT_S
            )
        except (OSError, TimeoutError):
            raise _Refused(host, "connect_failed") from None

    async def _address(self, host: str, port: int) -> tuple[str, int]:
        """The checked address to connect to, or a refusal."""
        host = host.lower().rstrip(".")
        if host.endswith(FIXTURE_SUFFIX) and self._fixtures:
            target = self._fixtures.get(host) or self._fixtures.get("*")
            if target is None:
                raise _Refused(host, "dns_failed")
            return target
        literal = ip_literal(host)
        if literal is not None:
            addresses = [literal]
        else:
            try:
                addresses = list(dict.fromkeys(await self._resolver(host, port)))
            except (OSError, UnicodeError):
                addresses = []
            if not addresses:
                raise _Refused(host, "dns_failed")
        if not all(self._ip_allowed(a) for a in addresses):
            raise _Refused(host, "not_public")
        return _preferred(addresses), port

    def _note(self, refusal: Refusal) -> None:
        if refusal.reason != "connect_failed":
            logger.info("Browser request refused: %s (%s)", refusal.host, refusal.reason)
        if len(self.refusals) < MAX_REFUSALS_KEPT:
            self.refusals.append(refusal)


async def _read_head(reader: asyncio.StreamReader) -> bytes:
    try:
        head = await reader.readuntil(b"\r\n\r\n")
    except asyncio.LimitOverrunError:
        raise _Refused("", "bad_request") from None
    if len(head) > MAX_HEAD_BYTES:
        raise _Refused("", "bad_request")
    return head[:-4]


def _split_host_port(target: str) -> tuple[str, int]:
    host, _, port = target.rpartition(":")
    host = host.strip("[]").lower()
    if not host or not port.isdigit():
        raise _Refused(host, "bad_request")
    return host, int(port)


def _origin_head(method: str, path: str, version: str, header_lines: list[str]) -> bytes:
    """The request as a server expects it: origin-form path, no proxy headers, one
    request per connection."""
    kept = [
        line
        for line in header_lines
        if line and line.split(":", 1)[0].strip().lower() not in _DROPPED_HEADERS
    ]
    head = [f"{method} {path} {version}", *kept, "Connection: close", "", ""]
    return "\r\n".join(head).encode("latin-1")


def _preferred(addresses: list[str]) -> str:
    """IPv4 first, as for page fetch (many home networks lack working IPv6)."""
    for address in addresses:
        if ":" not in address:
            return address
    return addresses[0]


async def _pipe(
    client_r: asyncio.StreamReader,
    client_w: asyncio.StreamWriter,
    upstream_r: asyncio.StreamReader,
    upstream_w: asyncio.StreamWriter,
) -> None:
    async def copy(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
        while True:
            data = await asyncio.wait_for(src.read(CHUNK), IDLE_TIMEOUT_S)
            if not data:
                return
            dst.write(data)
            await dst.drain()

    tasks = [
        asyncio.create_task(copy(client_r, upstream_w)),
        asyncio.create_task(copy(upstream_r, client_w)),
    ]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        _close(upstream_w)


async def _answer(writer: asyncio.StreamWriter, status: int) -> None:
    with contextlib.suppress(Exception):
        writer.write(
            f"HTTP/1.1 {status} Refused\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode()
        )
        await writer.drain()


def _close(writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(Exception):
        writer.close()
