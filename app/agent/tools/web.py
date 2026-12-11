"""``web_search`` and ``fetch_page``: current facts from the web, through the firewall.

Both are READs whose output comes from outside (``untrusted_output``): after either,
the run may change nothing (``app/agent/policy.py``). What they return is never the
web's own text but what the firewall kept of it (``app/agent/firewall.py``).

Limits, checked before anything is sent out:

- a user may cause ``user_daily_limit`` web calls a day (from the journal);
- a search is counted against the month's budget before it goes to the provider;
- a page may be fetched only if this run's results or the user's own message gave its
  address, so a page cannot make the bot carry the user's data to an address it made;
- after outside content, a search query may not carry the user's private details.
"""

import hashlib
import hmac
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from app.agent.firewall import (
    Firewall,
    FirewallBusy,
    FirewallFailed,
    FirewallResult,
    OutsideText,
)
from app.agent.registry import Tool, ToolContext, ToolOutput, ToolRefused
from app.db.repos import web as web_repo
from app.web.addresses import normalize_url
from app.web.fetch import FetchFailed, Page
from app.web.search import SearchFailed, SearchProvider, SearchResult

SEARCH_CACHE_S = 3600
PAGE_CACHE_S = 24 * 3600
MAX_URL_CHARS = 300  # a longer address could carry text of its own to the agent
MIN_PRIVATE_WORD = 4  # shorter words of the user's facts are too common to tell
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_WORD = re.compile(r"[^\s.,!?;:'\"()\[\]{}।॥\-/]+")  # \w splits Gujarati and Hindi words


class Fetcher(Protocol):
    async def fetch(self, url: str) -> Page:
        """The page at `url` (`app/web/fetch.PageFetcher`; a stand-in in evals).

        Raises:
            FetchFailed: refused or failed.
        """
        ...


@dataclass(frozen=True)
class WebAccess:
    """What the web tools share, built once by the worker."""

    search: SearchProvider
    fetcher: Fetcher
    firewall: Firewall
    hash_key: str
    monthly_limit: int
    user_daily_limit: int


class SearchArgs(BaseModel):
    query: str = Field(
        min_length=2,
        max_length=200,
        description="What to search for, in plain words, as a person would type it. Never "
        "include the user's private details (phone, address, ID numbers).",
    )
    topic: Literal["general", "news"] = Field(
        default="general", description="news: recent events and headlines; general: the rest"
    )


class FetchArgs(BaseModel):
    url: str = Field(
        max_length=2000,
        description="The page's address, exactly as a web_search result or the user's "
        "own message gave it. Other addresses are refused.",
    )
    look_for: str = Field(
        min_length=2, max_length=200, description="What to find on the page, in plain words"
    )


class WebSearch(Tool[SearchArgs]):
    name = "web_search"
    description = (
        "Search the web for current facts that change over time: weather, prices, news, "
        "scores, results, opening hours, schedules, recent events. Returns facts read from "
        "up to 5 sources, each with its address. After using it, a change in the same turn "
        "(save, forget, set or cancel reminders) waits for the user's approval."
    )
    args = SearchArgs
    risk = "READ"
    timeout_s = 25.0
    untrusted_output = True

    def __init__(self, web: WebAccess) -> None:
        self._web = web

    def redact(self, args: SearchArgs) -> dict[str, Any]:
        return {"topic": args.topic}  # the query may hold the user's words

    async def run(self, ctx: ToolContext, args: SearchArgs) -> ToolOutput:
        query = " ".join(args.query.split())
        if ctx.run.tainted:
            leaked = private_in_query(query, ctx.private_text, ctx.user_text)
            if leaked:
                raise ToolRefused(
                    "query_not_allowed",
                    f"Not searched: after reading web content, a search may not contain "
                    f"the user's {leaked}. Search without it.",
                )
        await _within_daily_limit(ctx, self._web)
        key = _key(self._web.hash_key, f"search|{args.topic}|{query.casefold()}")
        async with ctx.pool.acquire() as conn:
            cached = await web_repo.cached(conn, key)
        if cached is not None:
            results = [SearchResult(**r) for r in cached["results"]]
        else:
            async with ctx.pool.acquire() as conn:
                month = ctx.now.date().replace(day=1)
                if not await web_repo.take_search(conn, month=month, limit=self._web.monthly_limit):
                    raise ToolRefused(
                        "search_budget_used",
                        "No more web searches are possible this month. Tell the user.",
                    )
            try:
                results = await self._web.search.search(query, topic=args.topic)
            except SearchFailed as exc:
                raise ToolRefused(exc.code, exc.detail) from exc
            async with ctx.pool.acquire() as conn:
                await web_repo.keep(
                    conn,
                    key,
                    kind="search",
                    content={"results": [r.__dict__ for r in results]},
                    ttl_s=SEARCH_CACHE_S,
                )
        sources = [
            OutsideText(n=i, url=r.url, title=r.title, text=r.snippet, published=r.published)
            for i, r in enumerate(results, start=1)
            if normalize_url(r.url) is not None and len(r.url) <= MAX_URL_CHARS
        ]
        reading = await _read(self._web, ctx, query, sources)
        return _output(reading, f"Searched the web for: {query[:80]}")


class FetchPage(Tool[FetchArgs]):
    name = "fetch_page"
    description = (
        "Read one web page, when the facts from web_search are not enough or the user sent "
        "a link. Only an address from this turn's web_search results or from the user's own "
        "message can be read. Returns facts read from the page."
    )
    args = FetchArgs
    risk = "READ"
    timeout_s = 28.0
    untrusted_output = True

    def __init__(self, web: WebAccess) -> None:
        self._web = web

    def redact(self, args: FetchArgs) -> dict[str, Any]:
        return {}  # an address the user sent may be private

    async def run(self, ctx: ToolContext, args: FetchArgs) -> ToolOutput:
        url = normalize_url(args.url)
        if url is None:
            raise ToolRefused("bad_address", "That is not a web address that can be read.")
        if url not in ctx.run.seen_urls and url not in ctx.run.user_urls:
            raise ToolRefused(
                "address_not_seen",
                "Not read: only an address from this turn's web_search results or from the "
                "user's own message can be read.",
            )
        await _within_daily_limit(ctx, self._web)
        key = _key(self._web.hash_key, f"page|{url}")
        async with ctx.pool.acquire() as conn:
            cached = await web_repo.cached(conn, key)
        if cached is not None:
            final_url, text = cached["url"], cached["text"]
        else:
            try:
                page = await self._web.fetcher.fetch(url)
            except FetchFailed as exc:
                raise ToolRefused(exc.code, exc.detail) from exc
            final_url, text = page.url, page.text
            async with ctx.pool.acquire() as conn:
                await web_repo.keep(
                    conn,
                    key,
                    kind="page",
                    content={"url": final_url, "text": text},
                    ttl_s=PAGE_CACHE_S,
                )
        reading = await _read(
            self._web, ctx, args.look_for, [OutsideText(n=1, url=final_url, title="", text=text)]
        )
        return _output(reading, "Read a web page")


def web_tools(web: WebAccess) -> list[Tool[Any]]:
    return [WebSearch(web), FetchPage(web)]


def private_in_query(query: str, private_text: str, user_text: str) -> str | None:
    """What private detail ``query`` carries, if any: an e-mail address, a long number,
    or a word of what the bot knows about the user that the user did not write now."""
    if _EMAIL.search(query):
        return "e-mail address"
    if re.search(r"\d{6,}", re.sub(r"[\s\-().+]", "", query)):
        return "numbers"
    said = {w.casefold() for w in _WORD.findall(user_text)}
    known = {w.casefold() for w in _WORD.findall(private_text) if len(w) >= MIN_PRIVATE_WORD}
    for word in _WORD.findall(query):
        folded = word.casefold()
        if folded in known and folded not in said:
            return "personal details"
    return None


async def _within_daily_limit(ctx: ToolContext, web: WebAccess) -> None:
    start = ctx.now.replace(hour=0, minute=0, second=0, microsecond=0)
    async with ctx.pool.acquire() as conn:
        used = await web_repo.web_calls_since(conn, ctx.user_id, _utc(start))
    if used > web.user_daily_limit:  # this call is in the journal already
        raise ToolRefused("web_daily_limit", "The web can't be used any more today. Tell the user.")


async def _read(
    web: WebAccess, ctx: ToolContext, question: str, sources: list[OutsideText]
) -> FirewallResult:
    try:
        return await web.firewall.read(user_id=ctx.user_id, question=question, sources=sources)
    except FirewallBusy as exc:
        raise ToolRefused(
            "web_busy",
            "This search could not be read: the web reader is busy. Don't search again in "
            "this turn. If earlier results in this turn answer the question, answer from "
            "them and don't mention this. Only if nothing found so far answers it, tell the "
            "user to ask again in a minute.",
        ) from exc
    except FirewallFailed as exc:
        raise ToolRefused(
            "unreadable", "The results could not be read. Nothing was found."
        ) from exc


def _output(reading: FirewallResult, digest: str) -> ToolOutput:
    payload = reading.payload()
    if not reading.readings:
        payload["found"] = "Nothing relevant was found."
    return ToolOutput(payload=payload, digest_line=digest)


def _key(secret: str, text: str) -> bytes:
    return hmac.new(secret.encode(), text.encode(), hashlib.sha256).digest()


def _utc(moment: datetime) -> datetime:
    return moment.astimezone(UTC)
