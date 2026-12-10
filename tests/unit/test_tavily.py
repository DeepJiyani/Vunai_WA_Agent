"""Tavily search behind ``SearchProvider``, against a mocked HTTP transport."""

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from app.web.search import MAX_RESULTS, SearchFailed, SearchResult, TavilySearch

BASE = "https://search.test/"
API_KEY = "tvly-test-key"
QUERY = "weather in Ahmedabad tomorrow"

Handler = Callable[[httpx.Request], httpx.Response]


def provider(handler: Handler) -> TavilySearch:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return TavilySearch(client, api_key=API_KEY, base_url=BASE)


def answer(results: list[Any], status: int = 200) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"results": results})

    return handle


def status_only(status: int) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"detail": f"error for {QUERY}"})

    return handle


def raising(error: Exception) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        raise error

    return handle


def item(n: int, **fields: Any) -> dict[str, Any]:
    return {
        "url": f"https://site{n}.example/page",
        "title": f"Title {n}",
        "content": f"Snippet {n}",
        **fields,
    }


async def failure(handler: Handler) -> SearchFailed:
    with pytest.raises(SearchFailed) as caught:
        await provider(handler).search(QUERY, topic="general")
    error = caught.value
    assert QUERY not in str(error) and QUERY not in error.detail
    assert "Ahmedabad" not in str(error)
    return error


async def test_the_request_carries_the_key_and_the_fixed_options() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"results": []})

    assert await provider(handle).search(QUERY, topic="news") == []
    assert len(seen) == 1
    request = seen[0]
    assert request.method == "POST"
    assert str(request.url) == "https://search.test/search"
    assert request.headers["authorization"] == f"Bearer {API_KEY}"
    body = json.loads(request.content)
    assert body["query"] == QUERY
    assert body["topic"] == "news"
    assert body["search_depth"] == "basic"
    assert body["max_results"] == MAX_RESULTS == 5
    assert body["include_answer"] is False
    assert "api_key" not in body  # the key goes in the header only


async def test_results_are_parsed() -> None:
    results = await provider(
        answer(
            [
                item(1, published_date="2026-12-09"),
                item(2),
                {"title": "No address", "content": "dropped"},
                {"url": "", "title": "Empty address"},
                "not an object",
            ]
        )
    ).search(QUERY, topic="general")
    assert results == [
        SearchResult(
            url="https://site1.example/page",
            title="Title 1",
            snippet="Snippet 1",
            published="2026-12-09",
        ),
        SearchResult(url="https://site2.example/page", title="Title 2", snippet="Snippet 2"),
    ]


async def test_a_result_with_odd_fields_keeps_its_address() -> None:
    results = await provider(
        answer(
            [{"url": "https://bare.example/", "title": None, "content": 7, "published_date": ""}]
        )
    ).search(QUERY, topic="general")
    assert results == [SearchResult(url="https://bare.example/", title="", snippet="")]


async def test_at_most_five_results() -> None:
    results = await provider(answer([item(n) for n in range(1, 9)])).search(QUERY, topic="general")
    assert [r.url for r in results] == [f"https://site{n}.example/page" for n in range(1, 6)]


async def test_no_results_field_is_no_results() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"query": QUERY})

    assert await provider(handle).search(QUERY, topic="general") == []


async def test_a_refused_key_makes_search_unavailable() -> None:
    assert (await failure(status_only(401))).code == "search_unavailable"


@pytest.mark.parametrize("status", [429, 432])
async def test_a_provider_limit_means_the_budget_is_used(status: int) -> None:
    assert (await failure(status_only(status))).code == "search_budget_used"


async def test_a_server_error_is_a_failed_search() -> None:
    assert (await failure(status_only(500))).code == "search_failed"


async def test_a_timeout() -> None:
    error = await failure(raising(httpx.ReadTimeout(f"timed out for {QUERY}")))
    assert error.code == "search_timeout"


async def test_an_unreachable_provider() -> None:
    error = await failure(raising(httpx.ConnectError(f"cannot connect for {QUERY}")))
    assert error.code == "search_unreachable"


async def test_an_answer_that_is_not_json() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=f"<html>{QUERY}</html>")

    assert (await failure(handle)).code == "search_failed"
