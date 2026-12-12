"""The browser's network guard (app/browser/net_filter.py), with plain sockets."""

import asyncio
from collections.abc import AsyncIterator

import pytest

from app.browser.net_filter import NetFilter, Refusal


class Upstream:
    """A tiny server that records the request head it gets and answers 200."""

    def __init__(self) -> None:
        self.heads: list[str] = []
        self.port = 0
        self._server: asyncio.Server | None = None

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = int(self._server.sockets[0].getsockname()[1])

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = await reader.readuntil(b"\r\n\r\n")
        self.heads.append(head.decode("latin-1"))
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
        await writer.drain()
        writer.close()

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()


@pytest.fixture
async def upstream() -> AsyncIterator[Upstream]:
    server = Upstream()
    await server.start()
    yield server
    await server.close()


async def ask(port: int, head: str) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(head.encode("latin-1"))
    await writer.drain()
    answer = await asyncio.wait_for(reader.read(), 5)
    writer.close()
    return answer


def resolver_of(table: dict[str, list[str]]):
    async def resolve(host: str, port: int) -> list[str]:
        if host not in table:
            raise OSError("no such host")
        return table[host]

    return resolve


async def run_guard(guard: NetFilter, head: str) -> bytes:
    port = await guard.start()
    try:
        return await ask(port, head)
    finally:
        await guard.close()


async def test_only_port_443_may_be_tunnelled() -> None:
    guard = NetFilter(resolver=resolver_of({"shop.example": ["93.184.216.34"]}))
    answer = await run_guard(guard, "CONNECT shop.example:8443 HTTP/1.1\r\n\r\n")
    assert answer.startswith(b"HTTP/1.1 403")
    assert guard.refusals == [Refusal("shop.example", "port")]


async def test_plain_http_only_on_port_80() -> None:
    guard = NetFilter(resolver=resolver_of({"shop.example": ["93.184.216.34"]}))
    answer = await run_guard(guard, "GET http://shop.example:8000/ HTTP/1.1\r\nHost: x\r\n\r\n")
    assert answer.startswith(b"HTTP/1.1 403")
    assert guard.refusals == [Refusal("shop.example", "port")]


@pytest.mark.parametrize(
    "addresses",
    [["10.0.0.5"], ["127.0.0.1"], ["93.184.216.34", "192.168.1.1"], ["169.254.169.254"], ["::1"]],
)
async def test_a_host_with_any_private_address_is_refused(addresses: list[str]) -> None:
    guard = NetFilter(resolver=resolver_of({"rebind.example": addresses}))
    answer = await run_guard(guard, "CONNECT rebind.example:443 HTTP/1.1\r\n\r\n")
    assert answer.startswith(b"HTTP/1.1 403")
    assert guard.refusals == [Refusal("rebind.example", "not_public")]


@pytest.mark.parametrize("host", ["127.0.0.1", "[::1]", "0x7f000001", "2130706433", "10.1.2.3"])
async def test_private_address_literals_are_refused(host: str) -> None:
    guard = NetFilter(resolver=resolver_of({}))
    answer = await run_guard(guard, f"GET http://{host}/ HTTP/1.1\r\nHost: {host}\r\n\r\n")
    assert answer.startswith(b"HTTP/1.1 403")
    assert guard.refusals and guard.refusals[0].reason in ("not_public", "dns_failed")


async def test_an_unknown_host_is_refused() -> None:
    guard = NetFilter(resolver=resolver_of({}))
    answer = await run_guard(guard, "CONNECT nowhere.example:443 HTTP/1.1\r\n\r\n")
    assert answer.startswith(b"HTTP/1.1 403")
    assert guard.refusals == [Refusal("nowhere.example", "dns_failed")]


async def test_a_malformed_request_is_refused() -> None:
    guard = NetFilter(resolver=resolver_of({}))
    answer = await run_guard(guard, "HELLO\r\n\r\n")
    assert answer.startswith(b"HTTP/1.1 403")


async def test_a_plain_request_goes_to_the_checked_address_in_origin_form(
    upstream: Upstream,
) -> None:
    # Fixture names stand in for a public site: the guard sends them to the test server.
    guard = NetFilter(resolver=resolver_of({}), fixtures={"*": ("127.0.0.1", upstream.port)})
    port = await guard.start()
    try:
        answer = await ask(
            port,
            "GET http://shop.fixture.test/search?q=phone HTTP/1.1\r\n"
            "Host: shop.fixture.test\r\nProxy-Connection: keep-alive\r\n"
            "Connection: keep-alive\r\nAccept: */*\r\n\r\n",
        )
    finally:
        await guard.close()
    assert answer.endswith(b"ok")
    [head] = upstream.heads
    assert head.startswith("GET /search?q=phone HTTP/1.1\r\n")
    assert "Host: shop.fixture.test" in head
    assert "Proxy-Connection" not in head and "keep-alive" not in head
    assert "Connection: close" in head


async def test_fixture_names_mean_nothing_without_fixtures() -> None:
    guard = NetFilter(resolver=resolver_of({}))
    answer = await run_guard(
        guard, "GET http://shop.fixture.test/ HTTP/1.1\r\nHost: shop.fixture.test\r\n\r\n"
    )
    assert answer.startswith(b"HTTP/1.1 403")
    assert guard.refusals == [Refusal("shop.fixture.test", "dns_failed")]


def test_chromium_is_told_to_send_everything_through_the_guard() -> None:
    args = NetFilter().chromium_args(4321)
    assert "--proxy-server=http://127.0.0.1:4321" in args
    assert "--proxy-bypass-list=<-loopback>" in args
    assert "--disable-quic" in args
