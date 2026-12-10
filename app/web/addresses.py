"""Web addresses: which links we will open, and which machines we will talk to.

The assistant opens links that people send it, so a link is untrusted input. A link
could point at this PC (``http://127.0.0.1/``), the home router (``http://192.168.1.1/``)
or a cloud metadata service (``http://169.254.169.254/``). We open only plain http(s)
links on the standard ports, and the fetcher talks only to public internet addresses.
"""

import ipaddress
import re
from urllib.parse import urlsplit

MAX_URL_LENGTH = 2000
DEFAULT_PORTS = {"http": 80, "https": 443}

_HOST_NAME = re.compile(r"^[a-z0-9_.-]+$")
_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"]+", re.IGNORECASE)
_TRAILING = ".,;:!?)]}>'\"।॥"  # । and ॥: the Devanagari danda and double danda
_PAIRS = {")": "(", "]": "[", "}": "{"}

# Ranges that are not "the public internet", on top of what ``ipaddress`` already knows.
_BLOCKED_V4 = tuple(
    ipaddress.IPv4Network(n)
    for n in (
        "0.0.0.0/8",  # "this network", including 0.0.0.0
        "10.0.0.0/8",
        "100.64.0.0/10",  # carrier-grade NAT
        "127.0.0.0/8",
        "169.254.0.0/16",  # link-local, where cloud metadata services live
        "172.16.0.0/12",
        "192.168.0.0/16",
        "224.0.0.0/4",  # multicast
        "240.0.0.0/4",  # reserved, including 255.255.255.255
    )
)
_BLOCKED_V6 = tuple(
    ipaddress.IPv6Network(n) for n in ("fc00::/7", "fe80::/10", "ff00::/8", "::/128", "::1/128")
)
_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")
_V4_COMPATIBLE = ipaddress.IPv6Network("::/96")


def normalize_url(url: str) -> str | None:
    """The link in a standard form, or None when we will not open it.

    Only http and https, with a host, no ``user:pass@``, on port 80 or 443. The scheme
    and host are lower-cased (non-ASCII hosts IDNA-encoded), the default port and the
    fragment are dropped, the path and query are kept as they are.
    """
    url = url.strip()
    if not url or len(url) > MAX_URL_LENGTH or any(c.isspace() or ord(c) < 32 for c in url):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in DEFAULT_PORTS or "@" in parts.netloc:
        return None
    if port is not None and port not in (80, 443):
        return None
    host = _normal_host(parts.hostname or "")
    if host is None:
        return None
    netloc = f"[{host}]" if ":" in host else host
    if port is not None and port != DEFAULT_PORTS[scheme]:
        netloc = f"{netloc}:{port}"
    query = f"?{parts.query}" if parts.query else ""
    return f"{scheme}://{netloc}{parts.path or '/'}{query}"


def _normal_host(host: str) -> str | None:
    """The host lower-cased and in ASCII (IDNA), or None when it is not a usable host."""
    if not host or "%" in host:
        return None
    if ":" in host:  # urlsplit gives an IPv6 literal without its brackets
        try:
            return str(ipaddress.IPv6Address(host))
        except ValueError:
            return None
    if not host.isascii():
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            return None
    host = host.lower()
    return host if _HOST_NAME.match(host) else None


def find_urls(text: str) -> list[str]:
    """The http(s) links in a message, as written, in order and without repeats.

    Punctuation that ends a sentence (``.``, ``)``, ``।`` and the like) is not part of
    the link; a closing bracket stays when the link itself opened it.
    """
    found: list[str] = []
    for match in _URL_IN_TEXT.finditer(text):
        url = _strip_trailing(match.group(0))
        if url not in found and len(url) > len("https://"):
            found.append(url)
    return found


def _strip_trailing(url: str) -> str:
    while url and url[-1] in _TRAILING:
        last = url[-1]
        opener = _PAIRS.get(last)
        if opener is not None and url.count(opener) >= url.count(last):
            break  # the bracket belongs to the link, e.g. .../Python_(language)
        url = url[:-1]
    return url


def ip_literal(host: str) -> str | None:
    """The address a host stands for when it is written as an IP, else None.

    Besides the usual forms this reads the old shorthand that browsers and ``inet_aton``
    still accept (``2130706433``, ``0x7f.0.0.1``, ``0177.0.0.1``, ``127.1``), so such a
    host cannot slip past the public-address check as if it were a name.
    """
    host = host.strip("[]")
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    return _shorthand_ipv4(host)


def _shorthand_ipv4(host: str) -> str | None:
    pieces = host.split(".")
    if not 1 <= len(pieces) <= 4:
        return None
    numbers: list[int] = []
    for piece in pieces:
        try:
            if piece.lower().startswith("0x"):
                numbers.append(int(piece[2:] or "0", 16))
            elif len(piece) > 1 and piece.startswith("0"):
                numbers.append(int(piece, 8))
            elif piece.isdigit():
                numbers.append(int(piece))
            else:
                return None
        except ValueError:
            return None
    *leading, last = numbers
    if any(n > 255 for n in leading) or last >= 256 ** (5 - len(numbers)):
        return None
    value = 0
    for n in leading:
        value = value * 256 + n
    value = value * 256 ** (5 - len(numbers)) + last
    return str(ipaddress.IPv4Address(value))


def is_public_ip(address: str) -> bool:
    """True only for an address on the public internet; anything unclear is False."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        embedded = _embedded_ipv4(ip)
        if embedded is not None:
            return _is_public_v4(embedded)
        if ip.scope_id or any(ip in net for net in _BLOCKED_V6):
            return False
        return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_site_local)
    return _is_public_v4(ip)


def _is_public_v4(ip: ipaddress.IPv4Address) -> bool:
    if any(ip in net for net in _BLOCKED_V4):
        return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_unspecified)


def _embedded_ipv4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """The IPv4 address an IPv6 address carries (mapped, compatible, NAT64, 6to4, Teredo)."""
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip.sixtofour is not None:
        return ip.sixtofour
    if ip.teredo is not None:
        return ip.teredo[1]
    if ip in _NAT64 or (ip in _V4_COMPATIBLE and int(ip) > 1):
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None
