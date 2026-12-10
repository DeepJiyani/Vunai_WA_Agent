"""Fetching one web page safely, for links people send the assistant.

The danger with fetching links on someone's behalf is that the link (or a redirect
it leads to) points inside the network: this PC, the router, a cloud metadata
service. Checking the host name is not enough, because a name can resolve to a
public address when we check and to a private one when we connect (DNS rebinding).
So each hop is resolved once, every address it gave is checked, and we connect to
that exact address: the request goes to the IP, the ``Host`` header carries the
real name, and for https the TLS handshake (SNI and certificate check) uses the real
name too, through httpcore's ``sni_hostname`` request extension.

Redirects are followed by hand so every hop gets the same checks. Size and time are
capped, and only HTML and plain text are read. Logs carry only result codes, never
addresses or page content.
"""

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from app.core.logging import get_logger
from app.web.addresses import DEFAULT_PORTS, ip_literal, is_public_ip, normalize_url
from app.web.extract import extract_text

logger = get_logger("web.fetch")

USER_AGENT = "Mozilla/5.0 (compatible; WA-Agent/1.0)"
ACCEPT = "text/html,text/plain;q=0.9"
READABLE_TYPES = frozenset({"text/html", "application/xhtml+xml", "text/plain"})
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})

Resolver = Callable[[str, int], Awaitable[list[str]]]


@dataclass(frozen=True)
class Page:
    """A fetched page: where it ended up (after redirects) and its readable text."""

    url: str
    content_type: str
    text: str
    truncated: bool


class FetchFailed(Exception):
    """The page could not be fetched. ``detail`` is a short sentence for the model."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


async def system_resolver(host: str, port: int) -> list[str]:
    """The addresses the system's DNS gives for a host, in its order of preference."""
    literal = ip_literal(host)
    if literal is not None:
        return [literal]
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


@dataclass(frozen=True)
class _Hop:
    """One request, pinned to an address we checked."""

    request_url: str
    host_header: str
    extensions: dict[str, str]


class PageFetcher:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        resolver: Resolver = system_resolver,
        ip_allowed: Callable[[str], bool] = is_public_ip,
        timeout_s: float = 10.0,
        max_bytes: int = 2_000_000,
        max_chars: int = 12_000,
        max_redirects: int = 3,
    ) -> None:
        self._client = client
        self._resolver = resolver
        self._ip_allowed = ip_allowed
        self._timeout_s = timeout_s
        self._max_bytes = max_bytes
        self._max_chars = max_chars
        self._max_redirects = max_redirects

    async def fetch(self, url: str) -> Page:
        """The page at ``url`` as text. Raises FetchFailed with a code when it cannot."""
        try:
            async with asyncio.timeout(self._timeout_s):
                page = await self._fetch(url)
        except TimeoutError:
            failure = FetchFailed("timeout", "The page took too long to load.")
        except FetchFailed as exc:
            failure = exc
        except httpx.ConnectTimeout:
            failure = FetchFailed("connect_failed", "Could not connect to the website.")
        except httpx.TimeoutException:
            failure = FetchFailed("timeout", "The page took too long to load.")
        except httpx.HTTPError:
            failure = FetchFailed("connect_failed", "Could not connect to the website.")
        except httpx.InvalidURL:
            failure = FetchFailed("bad_address", "That web address is not valid.")
        else:
            logger.info(
                "web fetch ok: type=%s chars=%d truncated=%s",
                page.content_type,
                len(page.text),
                page.truncated,
            )
            return page
        logger.info("web fetch failed: code=%s", failure.code)
        raise failure

    async def _fetch(self, url: str) -> Page:
        current = normalize_url(url)
        if current is None:
            raise FetchFailed("bad_address", "That web address is not one I can open.")
        for _ in range(self._max_redirects + 1):
            hop = await self._pin(current)
            async with self._client.stream(
                "GET",
                hop.request_url,
                headers={
                    "Host": hop.host_header,
                    "User-Agent": USER_AGENT,
                    "Accept": ACCEPT,
                    # One connection per request: a pooled connection to the same IP must
                    # never carry a request for another host name.
                    "Connection": "close",
                },
                extensions=hop.extensions,
                follow_redirects=False,
            ) as response:
                location = response.headers.get("location")
                if response.status_code in REDIRECT_STATUSES and location:
                    following = normalize_url(urljoin(current, location.strip()))
                    if following is None:
                        raise FetchFailed(
                            "bad_address", "The page redirects to an address I cannot open."
                        )
                    current = following
                    continue
                return await self._read(current, response)
        raise FetchFailed("too_many_redirects", "The page redirects too many times.")

    async def _pin(self, url: str) -> _Hop:
        """Resolve the host once, check every address, and aim the request at one."""
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = parts.port or DEFAULT_PORTS[parts.scheme]
        literal = ip_literal(host)
        if literal is not None:
            addresses = [literal]
        else:
            try:
                addresses = list(dict.fromkeys(await self._resolver(host, port)))
            except (OSError, UnicodeError):  # socket.gaierror is an OSError
                addresses = []
            if not addresses:
                raise FetchFailed("dns_failed", "That website's name could not be found.")
        if not all(self._ip_allowed(address) for address in addresses):
            raise FetchFailed(
                "not_public", "That address is on a private network, so I will not open it."
            )
        address = _preferred(addresses)
        pinned_host = f"[{address}]" if ":" in address else address
        netloc = pinned_host if parts.port is None else f"{pinned_host}:{parts.port}"
        request_url = urlunsplit((parts.scheme, netloc, parts.path, parts.query, ""))
        extensions = {"sni_hostname": host} if parts.scheme == "https" else {}
        return _Hop(request_url=request_url, host_header=parts.netloc, extensions=extensions)

    async def _read(self, url: str, response: httpx.Response) -> Page:
        status = response.status_code
        if status >= 300:
            raise FetchFailed("http_error", f"The website answered with HTTP status {status}.")
        content_type = response.headers.get("content-type", "")
        media_type = content_type.split(";", 1)[0].strip().lower()
        if media_type not in READABLE_TYPES:
            raise FetchFailed("unsupported_type", "That link is not a web page or text I can read.")
        declared = response.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > self._max_bytes:
            raise FetchFailed("too_large", "The page is too large to read.")
        chunks: list[bytes] = []
        received = 0
        async for chunk in response.aiter_bytes():
            received += len(chunk)
            if received > self._max_bytes:
                raise FetchFailed("too_large", "The page is too large to read.")
            chunks.append(chunk)
        text, truncated = extract_text(b"".join(chunks), content_type, max_chars=self._max_chars)
        return Page(url=url, content_type=media_type, text=text, truncated=truncated)


def _preferred(addresses: list[str]) -> str:
    """The first IPv4 address if there is one (many home networks lack working IPv6)."""
    for address in addresses:
        try:
            if isinstance(ipaddress.ip_address(address), ipaddress.IPv4Address):
                return address
        except ValueError:
            continue
    return addresses[0]
