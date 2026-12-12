"""One browser for one run (Phase 8): a fresh Chromium context behind the network
guard, the read-only rules, and the actions the sub-agent may take.

Rules enforced here, by code:

- every request goes through ``NetFilter`` (public addresses only);
- a page navigation that sends a form (any method but GET) is aborted;
- the main frame stays on the run's allowed sites; a popup on another site is closed;
- a click on something that looks like buying, paying, booking, submitting or signing
  in is refused, as is a click on a POST form's submit button;
- password and payment fields are never typed into;
- downloads, service workers and dialogs are refused or dismissed.

Every action returns an ``Outcome``; a refusal is not an error, the sub-agent is told
why and may take another path.
"""

import asyncio
import contextlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal

from playwright.async_api import (
    Browser,
    BrowserContext,
    Page,
    Playwright,
    Request,
    Route,
    async_playwright,
)
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeout

from app.browser.net_filter import NetFilter
from app.browser.reader import PageView, build_view
from app.browser.sites import is_secret_field, looks_committing, on_allowed_site
from app.core.logging import get_logger
from app.integrations.base import Image

logger = get_logger("browser.controller")

NAV_TIMEOUT_MS = 20_000
ACTION_TIMEOUT_MS = 5_000
SNAPSHOT_TIMEOUT_MS = 5_000
SETTLE_S = 0.6
SCROLL_PX = 800
MAX_TYPED = 200
ALLOWED_KEYS = frozenset(
    {"Enter", "Escape", "Tab", "ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight", "PageDown"}
)
VIEWPORT = {"width": 1280, "height": 900}

Status = Literal["ok", "refused", "failed"]

_ELEMENT_FACTS = """(el) => {
  const form = el.form || el.closest('form');
  const label = el.labels && el.labels.length ? el.labels[0].innerText : '';
  return {
    tag: el.tagName.toLowerCase(),
    type: (el.getAttribute('type') || '').toLowerCase(),
    autocomplete: el.getAttribute('autocomplete') || '',
    name: el.getAttribute('name') || '',
    id: el.id || '',
    placeholder: el.getAttribute('placeholder') || '',
    'aria-label': el.getAttribute('aria-label') || '',
    label: label,
    text: (el.innerText || el.value || '').slice(0, 200),
    formMethod: form ? (form.getAttribute('method') || 'get').toLowerCase() : '',
    submits: !!form && (el.type === 'submit'
      || (el.tagName === 'BUTTON' && !el.getAttribute('type'))),
  };
}"""


@dataclass(frozen=True)
class Outcome:
    status: Status
    note: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "ok"


@dataclass
class Session:
    """What one browser has done: the guard's and the page rules' refusals."""

    refusals: list[str] = field(default_factory=list)


class BrowserController:
    """Use as ``async with BrowserController(sites, ...) as browser:``."""

    def __init__(
        self,
        sites: Sequence[str],
        *,
        net: NetFilter | None = None,
        headed: bool = False,
        playwright: Playwright | None = None,
    ) -> None:
        self.sites = tuple(sites)
        self.net = net or NetFilter()
        self.headed = headed
        self.session = Session()
        self._own_playwright = playwright is None
        self._pw: Playwright | None = playwright
        self._pw_cm: Any = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self.view: PageView | None = None

    # --- life ------------------------------------------------------------------------

    async def __aenter__(self) -> "BrowserController":
        port = await self.net.start()
        if self._pw is None:
            self._pw_cm = async_playwright()
            self._pw = await self._pw_cm.__aenter__()
        assert self._pw is not None
        self._browser = await self._pw.chromium.launch(
            headless=not self.headed, args=self.net.chromium_args(port)
        )
        self._context = await self._browser.new_context(
            viewport=VIEWPORT,  # type: ignore[arg-type]
            locale="en-IN",
            timezone_id="Asia/Kolkata",
            accept_downloads=False,
            service_workers="block",
            java_script_enabled=True,
        )
        self._context.set_default_timeout(ACTION_TIMEOUT_MS)
        self._context.set_default_navigation_timeout(NAV_TIMEOUT_MS)
        await self._context.route("**/*", self._guard)
        self._page = await self._context.new_page()
        self._watch(self._page)
        # Registered after the first page, so only popups and new tabs reach it.
        self._context.on("page", self._on_new_page)
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            if self._context is not None:
                await self._context.close()
        with contextlib.suppress(Exception):
            if self._browser is not None:
                await self._browser.close()
        if self._own_playwright and self._pw_cm is not None:
            with contextlib.suppress(Exception):
                await self._pw_cm.__aexit__(None, None, None)
        await self.net.close()

    @property
    def page(self) -> Page:
        assert self._page is not None, "the browser is not open"
        return self._page

    @property
    def url(self) -> str:
        return self._page.url if self._page is not None else ""

    # --- what the sub-agent sees ----------------------------------------------------

    async def read(self) -> PageView:
        page = self.page
        try:
            tree = await page.locator("body").aria_snapshot_json(
                mode="ai", timeout=SNAPSHOT_TIMEOUT_MS
            )
        except PlaywrightError:
            tree = []
        try:
            title = await page.title()
        except PlaywrightError:
            title = ""
        self.view = build_view(tree, url=page.url, title=title)
        return self.view

    async def screenshot(self) -> Image | None:
        try:
            data = await self.page.screenshot(type="jpeg", quality=60, full_page=False)
        except PlaywrightError:
            return None
        return Image(data=data, mime_type="image/jpeg")

    # --- actions ---------------------------------------------------------------------

    async def goto(self, url: str) -> Outcome:
        if not on_allowed_site(url, self.sites):
            return Outcome("refused", "That address is not on the allowed sites.")
        return await self._navigate(lambda: self.page.goto(url, wait_until="domcontentloaded"))

    async def back(self) -> Outcome:
        return await self._navigate(lambda: self.page.go_back(wait_until="domcontentloaded"))

    async def click(self, number: int) -> Outcome:
        located = await self._element(number)
        if isinstance(located, Outcome):
            return located
        item, locator = located
        if item.blocked:
            return Outcome("refused", f"Not allowed: {item.blocked}.")
        facts = await self._facts(locator)
        if facts is not None:
            label = " ".join(str(facts.get(k) or "") for k in ("text", "aria-label"))
            if looks_committing(label):
                return Outcome("refused", "Not allowed: it may buy, pay, book, submit or sign in.")
            if facts.get("submits") and facts.get("formMethod") not in ("", "get"):
                return Outcome("refused", "Not allowed: it sends a form that changes something.")
        try:
            await locator.click(timeout=ACTION_TIMEOUT_MS)
        except PlaywrightTimeout:
            return Outcome("failed", "The element could not be clicked (covered or hidden).")
        except PlaywrightError as exc:
            return Outcome("failed", _short(exc))
        await self._settle()
        return self._after("Clicked.")

    async def type(self, number: int, text: str, enter: bool = False) -> Outcome:
        located = await self._element(number)
        if isinstance(located, Outcome):
            return located
        item, locator = located
        if item.blocked:
            return Outcome("refused", f"Not allowed: {item.blocked}.")
        facts = await self._facts(locator)
        if facts is None or is_secret_field({k: str(v) for k, v in facts.items()}):
            return Outcome("refused", "Not allowed: password or payment field.")
        value = text[:MAX_TYPED]
        if facts.get("type") == "date":
            value = iso_date(value) or value
        try:
            await locator.fill(value, timeout=ACTION_TIMEOUT_MS)
            shown = await locator.input_value(timeout=ACTION_TIMEOUT_MS)
            if enter:
                await locator.press("Enter", timeout=ACTION_TIMEOUT_MS)
        except PlaywrightError as exc:
            if facts.get("type") == "date":
                return Outcome("failed", "A date field takes a date like 2026-12-20.")
            return Outcome("failed", _short(exc))
        await self._settle()
        outcome = self._after(f"Typed. The field now holds: {shown[:MAX_TYPED]!r}.")
        return outcome

    async def select(self, number: int, option: str) -> Outcome:
        located = await self._element(number)
        if isinstance(located, Outcome):
            return located
        _, locator = located
        try:
            await locator.select_option(label=option, timeout=ACTION_TIMEOUT_MS)
        except PlaywrightError:
            try:  # a list that is not a <select>: open it and click the option
                await locator.click(timeout=ACTION_TIMEOUT_MS)
                await self.page.get_by_role("option", name=option, exact=True).first.click(
                    timeout=ACTION_TIMEOUT_MS
                )
            except PlaywrightError as exc:
                return Outcome("failed", _short(exc))
        await self._settle()
        return self._after("Selected.")

    async def press(self, key: str) -> Outcome:
        if key not in ALLOWED_KEYS:
            return Outcome("refused", f"Only these keys: {', '.join(sorted(ALLOWED_KEYS))}.")
        try:
            await self.page.keyboard.press(key)
        except PlaywrightError as exc:
            return Outcome("failed", _short(exc))
        await self._settle()
        return self._after("Pressed.")

    async def scroll(self, direction: str) -> Outcome:
        delta = SCROLL_PX if direction != "up" else -SCROLL_PX
        try:
            before = await self.page.evaluate("[scrollX, scrollY, document.body.scrollHeight]")
            await self.page.mouse.wheel(0, delta)
            await asyncio.sleep(SETTLE_S)
            after = await self.page.evaluate("[scrollX, scrollY, document.body.scrollHeight]")
        except PlaywrightError as exc:
            return Outcome("failed", _short(exc))
        if after == before:
            edge = "bottom" if delta > 0 else "top"
            return Outcome("ok", f"Nothing moved: this is the {edge} of the page.")
        return Outcome("ok", "Scrolled.")

    async def wait(self, seconds: float) -> Outcome:
        await asyncio.sleep(max(0.0, min(seconds, 5.0)))
        return Outcome("ok", "Waited.")

    # --- inner workings --------------------------------------------------------------

    async def _element(self, number: int):
        if self.view is None:
            return Outcome("failed", "Read the page first.")
        item = self.view.item(number)
        if item is None:
            return Outcome("failed", f"There is no item [{number}] on this page.")
        return item, self.page.locator(f"aria-ref={item.ref}")

    async def _facts(self, locator) -> dict[str, Any] | None:
        try:
            return await locator.evaluate(_ELEMENT_FACTS, timeout=ACTION_TIMEOUT_MS)
        except PlaywrightError:
            return None

    async def _navigate(self, go) -> Outcome:
        before = len(self.session.refusals)
        try:
            response = await go()
        except PlaywrightTimeout:
            return Outcome("failed", "The page took too long to load.")
        except PlaywrightError as exc:
            if len(self.session.refusals) > before:
                return Outcome("refused", self.session.refusals[-1])
            return Outcome("failed", _short(exc))
        await self._settle()
        if response is not None and response.status == 403 and self.net.refusals:
            return Outcome("refused", "That address is not allowed (private network or port).")
        return self._after("Loaded.")

    def _after(self, note: str) -> Outcome:
        if not on_allowed_site(self.page.url, self.sites):
            return Outcome("refused", "The page left the allowed sites.")
        return Outcome("ok", note)

    async def _settle(self) -> None:
        with contextlib.suppress(PlaywrightError):
            await self.page.wait_for_load_state("domcontentloaded", timeout=NAV_TIMEOUT_MS)
        await asyncio.sleep(SETTLE_S)

    async def _guard(self, route: Route, request: Request) -> None:
        """Every request of the browser, before it leaves Chromium."""
        try:
            if request.is_navigation_request():
                if request.method != "GET":
                    self._refuse("A form that sends data was stopped (read-only).")
                    await route.abort("blockedbyclient")
                    return
                if request.frame.parent_frame is None and not on_allowed_site(
                    request.url, self.sites
                ):
                    self._refuse("A page on another site was stopped.")
                    await route.abort("blockedbyclient")
                    return
            await route.continue_()
        except PlaywrightError:
            pass  # the page or browser went away meanwhile

    def _refuse(self, why: str) -> None:
        self.session.refusals.append(why)
        logger.info("Browser navigation refused: %s", why)

    def _watch(self, page: Page) -> None:
        page.on("dialog", lambda dialog: asyncio.ensure_future(_dismiss(dialog)))

    def _on_new_page(self, page: Page) -> None:
        """A popup or new tab: keep it if it is on an allowed site, else close it."""
        self._watch(page)

        async def adopt() -> None:
            with contextlib.suppress(PlaywrightError):
                await page.wait_for_load_state("domcontentloaded", timeout=NAV_TIMEOUT_MS)
            if on_allowed_site(page.url, self.sites):
                self._page = page
            else:
                self._refuse("A popup on another site was closed.")
                with contextlib.suppress(PlaywrightError):
                    await page.close()

        if page is not self._page:
            asyncio.ensure_future(adopt())


_DATE_FORMATS = ("%Y-%m-%d", "%d %B %Y", "%d %b %Y", "%B %d %Y", "%b %d %Y", "%d.%m.%Y")


def iso_date(text: str) -> str | None:
    """A date as a date field takes it (``2026-12-20``), from the ways people and models
    write it. ``12/20/2026`` is read as month first only when it cannot be a day first
    (India writes the day first)."""
    raw = " ".join(text.replace(",", " ").split())
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    parts = raw.replace("-", "/").split("/")
    if len(parts) == 3 and all(p.isdigit() for p in parts) and len(parts[2]) == 4:
        first, second, year = (int(p) for p in parts)
        day, month = (second, first) if first <= 12 < second else (first, second)
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            return None
    return None


async def _dismiss(dialog) -> None:
    with contextlib.suppress(PlaywrightError):
        await dialog.dismiss()


def _short(exc: BaseException) -> str:
    return (str(exc).splitlines() or ["Failed."])[0][:200]
