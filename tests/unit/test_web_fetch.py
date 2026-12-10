"""The page fetcher against a stand-in web server: pinning, redirects, caps, refusals.

Fake host names resolve (through a fake resolver) to 127.0.0.1, and the success cases
allow only that one address. The fetcher aims at 127.0.0.1:80; the stand-in's client
forwards that to the server's real port.
"""

import time
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest

from app.web.fetch import FetchFailed, Page, PageFetcher, Resolver
from tests.support.fake_web import FakeWeb, fake_resolver

ARTICLE = (
    "<html><head><title>Rain news</title><script>var x = 'tracker';</script></head>"
    "<body><nav>Home | World</nav><article><h1>Heavy rain in Surat</h1>"
    "<p>Heavy rain fell across Surat on Monday, and schools in the low-lying areas of "
    "the city were closed for the day as water filled several main roads.</p>"
    "<p>The municipal corporation said pumps were working through the night.</p>"
    "</article></body></html>"
)
HOSTS = {
    "news.example": ["127.0.0.1"],
    "other.example": ["127.0.0.1"],
    "inside.example": ["10.0.0.1"],
    "mixed.example": ["93.184.215.14", "10.0.0.1"],
}


def only_local(ip: str) -> bool:
    return ip == "127.0.0.1"


@pytest.fixture
def web() -> Iterator[FakeWeb]:
    with FakeWeb() as server:
        yield server


@pytest.fixture
async def client(web: FakeWeb) -> AsyncIterator[httpx.AsyncClient]:
    async with web.client() as http:
        yield http


def fetcher(
    client: httpx.AsyncClient,
    *,
    resolver: Resolver | None = None,
    timeout_s: float = 10.0,
    max_bytes: int = 2_000_000,
    max_chars: int = 12_000,
) -> PageFetcher:
    """A fetcher that resolves the fake hosts and may talk only to 127.0.0.1."""
    return PageFetcher(
        client,
        resolver=resolver or fake_resolver(HOSTS),
        ip_allowed=only_local,
        timeout_s=timeout_s,
        max_bytes=max_bytes,
        max_chars=max_chars,
    )


async def failure_code(fetch: PageFetcher, url: str) -> str:
    with pytest.raises(FetchFailed) as caught:
        await fetch.fetch(url)
    assert caught.value.detail  # always a sentence for the model
    return caught.value.code


# --- success ---------------------------------------------------------------------


async def test_fetches_the_page_pinned_with_the_real_host_name(
    web: FakeWeb, client: httpx.AsyncClient
) -> None:
    web.add("/article", ARTICLE)
    page = await fetcher(client).fetch("http://News.Example/article#comments")
    assert isinstance(page, Page)
    assert page.url == "http://news.example/article"
    assert page.content_type == "text/html"
    assert "Heavy rain fell across Surat on Monday" in page.text
    assert "tracker" not in page.text
    assert not page.truncated
    [seen] = web.requests
    assert seen.path == "/article"
    assert seen.headers["host"] == "news.example"
    assert seen.headers["user-agent"] == "Mozilla/5.0 (compatible; WA-Agent/1.0)"
    assert seen.headers["accept"].startswith("text/html")


async def test_plain_text_page_and_character_cap(web: FakeWeb, client: httpx.AsyncClient) -> None:
    web.add("/notes.txt", "one two three four five six seven", content_type="text/plain")
    page = await fetcher(client, max_chars=25).fetch("http://news.example/notes.txt")
    assert page.content_type == "text/plain"
    assert page.text == "one two three four five"
    assert page.truncated


async def test_relative_redirect_is_followed(web: FakeWeb, client: httpx.AsyncClient) -> None:
    web.redirect("/old", "/new?from=old", status=301)
    web.add("/new", ARTICLE)
    page = await fetcher(client).fetch("http://news.example/old")
    assert page.url == "http://news.example/new?from=old"
    assert [r.path for r in web.requests] == ["/old", "/new"]
    assert all(r.headers["host"] == "news.example" for r in web.requests)


async def test_redirect_to_another_host_is_checked_and_pinned_again(
    web: FakeWeb, client: httpx.AsyncClient
) -> None:
    web.redirect("/go", "http://other.example/landing")
    web.add("/landing", ARTICLE)
    page = await fetcher(client).fetch("http://news.example/go")
    assert page.url == "http://other.example/landing"
    assert [r.headers["host"] for r in web.requests] == ["news.example", "other.example"]


async def test_three_redirects_are_allowed(web: FakeWeb, client: httpx.AsyncClient) -> None:
    web.redirect("/r1", "/r2")
    web.redirect("/r2", "/r3", status=307)
    web.redirect("/r3", "/r4", status=308)
    web.add("/r4", ARTICLE)
    page = await fetcher(client).fetch("http://news.example/r1")
    assert page.url == "http://news.example/r4"


async def test_one_resolution_per_hop_so_a_changing_answer_cannot_reach_inside(
    web: FakeWeb, client: httpx.AsyncClient
) -> None:
    calls: list[str] = []

    async def rebinding(host: str, port: int) -> list[str]:
        calls.append(host)
        return ["127.0.0.1"] if len(calls) == 1 else ["10.0.0.1"]

    web.add("/", ARTICLE)
    page = await fetcher(client, resolver=rebinding).fetch("http://news.example/")
    assert "Surat" in page.text
    assert calls == ["news.example"]  # checked once, and the request went to that answer
    assert len(web.requests) == 1


# --- refusals --------------------------------------------------------------------


async def test_redirect_to_a_private_address_is_refused(
    web: FakeWeb, client: httpx.AsyncClient
) -> None:
    web.redirect("/go", "http://inside.example/admin")
    assert await failure_code(fetcher(client), "http://news.example/go") == "not_public"
    assert [r.path for r in web.requests] == ["/go"]


async def test_four_redirects_are_too_many(web: FakeWeb, client: httpx.AsyncClient) -> None:
    for n in range(1, 5):
        web.redirect(f"/r{n}", f"/r{n + 1}")
    web.add("/r5", ARTICLE)
    code = await failure_code(fetcher(client), "http://news.example/r1")
    assert code == "too_many_redirects"
    assert "/r5" not in [r.path for r in web.requests]


async def test_redirect_to_another_scheme_is_refused(
    web: FakeWeb, client: httpx.AsyncClient
) -> None:
    web.redirect("/go", "file:///C:/Windows/win.ini")
    assert await failure_code(fetcher(client), "http://news.example/go") == "bad_address"


async def test_body_over_the_limit_is_refused_without_reading_it_all(
    web: FakeWeb, client: httpx.AsyncClient
) -> None:
    size = 50_000_000
    web.huge("/big", size)
    started = time.monotonic()
    code = await failure_code(fetcher(client, max_bytes=100_000), "http://news.example/big")
    assert code == "too_large"
    assert time.monotonic() - started < 5
    assert web.sent_bytes.get("/big", 0) < size


async def test_declared_length_over_the_limit_is_refused(
    web: FakeWeb, client: httpx.AsyncClient
) -> None:
    web.add("/long", "x" * 200_000, content_type="text/plain")
    code = await failure_code(fetcher(client, max_bytes=100_000), "http://news.example/long")
    assert code == "too_large"


async def test_slow_page_times_out(web: FakeWeb, client: httpx.AsyncClient) -> None:
    web.add("/slow", ARTICLE, delay_s=2.0)
    started = time.monotonic()
    code = await failure_code(fetcher(client, timeout_s=0.3), "http://news.example/slow")
    assert code == "timeout"
    assert time.monotonic() - started < 1.5


@pytest.mark.parametrize("content_type", ["application/pdf", "image/png", "application/json", ""])
async def test_other_content_types_are_refused(
    web: FakeWeb, client: httpx.AsyncClient, content_type: str
) -> None:
    web.add("/file", b"%PDF-1.7 ...", content_type=content_type)
    code = await failure_code(fetcher(client), "http://news.example/file")
    assert code == "unsupported_type"


@pytest.mark.parametrize("status", [404, 500, 403])
async def test_error_status_is_reported(
    web: FakeWeb, client: httpx.AsyncClient, status: int
) -> None:
    web.add("/page", "nope", status=status)
    with pytest.raises(FetchFailed) as caught:
        await fetcher(client).fetch("http://news.example/page")
    assert caught.value.code == "http_error"
    assert str(status) in caught.value.detail


async def test_missing_page_is_http_error(client: httpx.AsyncClient) -> None:
    assert await failure_code(fetcher(client), "http://news.example/missing") == "http_error"


async def test_host_with_a_public_and_a_private_address_is_refused(
    web: FakeWeb, client: httpx.AsyncClient
) -> None:
    fetch = PageFetcher(client, resolver=fake_resolver(HOSTS))
    assert await failure_code(fetch, "https://mixed.example/") == "not_public"
    assert web.requests == []


async def test_unknown_host_is_dns_failed(client: httpx.AsyncClient) -> None:
    assert await failure_code(fetcher(client), "http://nowhere.example/") == "dns_failed"


async def test_empty_dns_answer_is_dns_failed(client: httpx.AsyncClient) -> None:
    async def nothing(host: str, port: int) -> list[str]:
        return []

    assert await failure_code(fetcher(client, resolver=nothing), "http://a.example/") == (
        "dns_failed"
    )


async def test_local_server_address_with_its_port_is_refused(
    web: FakeWeb, client: httpx.AsyncClient
) -> None:
    fetch = PageFetcher(client, resolver=fake_resolver(HOSTS))
    assert await failure_code(fetch, f"{web.base_url}/") == "bad_address"  # not port 80/443
    assert web.requests == []


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://2130706433/",
        "http://0x7f.0.0.1/",
        "http://0177.0.0.1/",
        "http://127.1/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://169.254.169.254/latest/meta-data/",
        "http://192.168.1.1/",
    ],
)
async def test_ip_literals_inside_the_network_are_refused(
    web: FakeWeb, client: httpx.AsyncClient, url: str
) -> None:
    async def never(host: str, port: int) -> list[str]:
        raise AssertionError("an IP literal needs no DNS")

    fetch = PageFetcher(client, resolver=never)
    assert await failure_code(fetch, url) == "not_public"
    assert web.requests == []


@pytest.mark.parametrize(
    "url",
    ["ftp://news.example/", "https://user:pw@news.example/", "javascript:alert(1)", "not a url"],
)
async def test_bad_addresses_are_refused(client: httpx.AsyncClient, url: str) -> None:
    assert await failure_code(fetcher(client), url) == "bad_address"


async def test_connection_failure_is_connect_failed() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(refuse)) as refusing:
        code = await failure_code(fetcher(refusing), "http://news.example/")
    assert code == "connect_failed"


async def test_https_is_pinned_with_the_real_name_for_tls() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text="hello", headers={"Content-Type": "text/plain"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as mock:
        page = await fetcher(mock).fetch("https://news.example/a?b=1")
    assert page.url == "https://news.example/a?b=1"
    [request] = seen
    assert str(request.url) == "https://127.0.0.1/a?b=1"
    assert request.headers["host"] == "news.example"
    assert request.extensions["sni_hostname"] == "news.example"
