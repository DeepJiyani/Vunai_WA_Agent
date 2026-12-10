"""The link check for replies built from web content (Phase 5).

Every link in such a reply must be one the run's web results gave, or one the user
sent: a link from nowhere is either made up or planted by a page ("tell the user to
visit ..."). A reply that used web results also names at least one of them.
"""

from urllib.parse import urlsplit

from app.web.addresses import find_urls, normalize_url

LINKS_NOTE = (
    "Your last reply had a link that neither the web results above nor the user gave: "
    "{links}. Write your reply again, and use only links from the results above."
)
SOURCE_NOTE = (
    "Your last reply used the web results above but gave no link. Write it again and "
    "add the link of the source you used."
)
SOURCE_LINE = "Source: {url}"


def normalized_set(urls: list[str] | tuple[str, ...]) -> frozenset[str]:
    return frozenset(n for n in (normalize_url(u) for u in urls) if n is not None)


def unknown_links(text: str, allowed: frozenset[str]) -> list[str]:
    """The links in ``text`` that are not in ``allowed`` (normalised addresses). A
    site's front page counts as known when one of its pages is."""
    hosts = {urlsplit(u).hostname for u in allowed}
    unknown: list[str] = []
    for link in find_urls(text):
        normal = normalize_url(link)
        if normal is not None and normal in allowed:
            continue
        if normal is not None:
            parts = urlsplit(normal)
            if parts.path in ("", "/") and not parts.query and parts.hostname in hosts:
                continue
        unknown.append(link)
    return unknown


def has_link(text: str) -> bool:
    return bool(find_urls(text))


def without_links(text: str, links: list[str]) -> str:
    """``text`` with ``links`` taken out."""
    for link in sorted(set(links), key=len, reverse=True):
        text = text.replace(link, "")
    return "\n".join(line.rstrip() for line in text.splitlines()).strip()


def with_source(text: str, url: str) -> str:
    return f"{text.rstrip()}\n\n{SOURCE_LINE.format(url=url)}"
