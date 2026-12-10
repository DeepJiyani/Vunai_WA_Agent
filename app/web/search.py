"""Web search behind a small interface, with Tavily as the provider.

The provider's answer is outside content: titles and snippets are written by strangers
and may carry instructions. Nothing here reads them; the firewall does
(``app/agent/firewall.py``). Errors never carry the query or the results.
"""

from dataclasses import dataclass
from typing import Literal, Protocol

import httpx

from app.core.logging import get_logger

logger = get_logger("web.search")

Topic = Literal["general", "news"]
MAX_RESULTS = 5
SEARCH_TIMEOUT_S = 10.0


@dataclass(frozen=True)
class SearchResult:
    url: str
    title: str
    snippet: str
    published: str | None = None  # as the provider gives it, e.g. "2026-12-09"


class SearchFailed(Exception):
    """The search could not be done. ``detail`` is a short sentence for the model."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


class SearchProvider(Protocol):
    async def search(self, query: str, *, topic: Topic) -> list[SearchResult]:
        """Up to ``MAX_RESULTS`` results.

        Raises:
            SearchFailed: the provider refused, failed or could not be reached.
        """
        ...


class TavilySearch:
    """Tavily's search API, "basic" depth (one credit a search)."""

    def __init__(self, client: httpx.AsyncClient, *, api_key: str, base_url: str) -> None:
        self._client = client
        self._api_key = api_key
        self._url = base_url.rstrip("/") + "/search"

    async def search(self, query: str, *, topic: Topic) -> list[SearchResult]:
        body = {
            "query": query,
            "topic": topic,
            "search_depth": "basic",
            "max_results": MAX_RESULTS,
            "include_answer": False,
            "include_raw_content": False,
            "include_images": False,
        }
        try:
            response = await self._client.post(
                self._url,
                json=body,
                headers={"Authorization": f"Bearer {self._api_key}"},
                timeout=SEARCH_TIMEOUT_S,
            )
        except httpx.TimeoutException as exc:
            raise SearchFailed("search_timeout", "The search took too long.") from exc
        except httpx.HTTPError as exc:
            logger.warning("Search could not reach the provider: %s", type(exc).__name__)
            raise SearchFailed(
                "search_unreachable", "The search service could not be reached."
            ) from exc

        status = response.status_code
        if status in (401, 403):
            logger.error("Search refused the API key (HTTP %s)", status)
            raise SearchFailed("search_unavailable", "Web search is not available right now.")
        if status in (429, 432, 433):  # rate limit, or the plan's credits are used up
            logger.warning("Search provider limit reached (HTTP %s)", status)
            raise SearchFailed("search_budget_used", "No more web searches are possible right now.")
        if status >= 400:
            logger.warning("Search failed with HTTP %s", status)
            raise SearchFailed("search_failed", "The search failed.")
        try:
            items = response.json().get("results") or []
        except ValueError as exc:
            raise SearchFailed(
                "search_failed", "The search gave an answer that could not be read."
            ) from exc
        return [r for r in (_result(item) for item in items[:MAX_RESULTS]) if r is not None]


def _result(item: object) -> SearchResult | None:
    if not isinstance(item, dict):
        return None
    url, title, content = item.get("url"), item.get("title"), item.get("content")
    if not isinstance(url, str) or not url:
        return None
    published = item.get("published_date")
    return SearchResult(
        url=url,
        title=title if isinstance(title, str) else "",
        snippet=content if isinstance(content, str) else "",
        published=published if isinstance(published, str) and published else None,
    )
