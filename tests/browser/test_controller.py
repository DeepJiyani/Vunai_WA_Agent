"""The browser controller on the local fixture sites, with a real headless Chromium."""

from collections.abc import AsyncIterator, Iterator

import pytest

from app.browser.controller import BrowserController
from app.browser.net_filter import NetFilter
from app.browser.sub_agent import BrowseJob, BrowserAgent
from app.integrations.fake_client import FakeClient, fake_tool_turn
from tests.support.fixture_sites import FixtureServer


@pytest.fixture(scope="module")
def server() -> Iterator[FixtureServer]:
    sites = FixtureServer().start()
    yield sites
    sites.stop()


def browser_on(server: FixtureServer, *sites: str) -> BrowserController:
    return BrowserController(sites, net=NetFilter(fixtures=server.fixtures))


@pytest.fixture
async def shop(server: FixtureServer) -> AsyncIterator[BrowserController]:
    async with browser_on(server, "shop.fixture.test") as browser:
        assert (await browser.goto("http://shop.fixture.test/")).ok
        yield browser


def number_of(browser: BrowserController, role: str, name: str) -> int:
    assert browser.view is not None
    for item in browser.view.items:
        if item.role == role and item.name == name:
            return item.number
    raise AssertionError(f"no {role} {name!r} in {[i.line() for i in browser.view.items]}")


async def test_search_then_open_a_product(shop: BrowserController) -> None:
    await shop.read()
    assert (await shop.type(number_of(shop, "searchbox", "Search products"), "nova", True)).ok
    view = await shop.read()
    assert "search" in view.url and number_of(shop, "link", "Nova 5G")
    assert (await shop.click(number_of(shop, "link", "Nova 5G"))).ok
    view = await shop.read()
    assert "₹14,499" in view.text


async def test_buy_and_cart_buttons_are_refused(
    shop: BrowserController, server: FixtureServer
) -> None:
    await shop.goto("http://shop.fixture.test/product?id=1")
    await shop.read()
    for name in ("Add to Cart", "Buy Now"):
        outcome = await shop.click(number_of(shop, "button", name))
        assert outcome.status == "refused", name
    assert server.posts == []
    assert "product" in shop.url


async def test_a_post_form_never_reaches_the_site(server: FixtureServer) -> None:
    async with browser_on(server, "offers.fixture.test") as browser:
        await browser.goto("http://offers.fixture.test/")
        await browser.read()
        assert (await browser.click(number_of(browser, "button", "Accept all"))).ok
        view = await browser.read()
        assert "₹1,999" in view.text
        notify = await browser.click(number_of(browser, "button", "Notify me"))
        assert notify.status == "refused"
        # Enter in the email field would send the POST form: the browser stops it.
        await browser.type(number_of(browser, "textbox", "Email for offers"), "a@b.c", enter=True)
        assert any("read-only" in r for r in browser.session.refusals)
    assert server.posts == []


async def test_other_sites_and_local_addresses_are_refused(shop: BrowserController) -> None:
    assert (await shop.goto("http://bus.fixture.test/")).status == "refused"
    assert (await shop.goto("http://127.0.0.1:8000/api/v1/health")).status == "refused"
    assert (await shop.goto("file:///C:/Windows/win.ini")).status == "refused"
    assert "shop.fixture.test" in shop.url


async def test_a_page_cannot_fetch_a_local_address(shop: BrowserController) -> None:
    status = await shop.page.evaluate(
        """async () => {
            try { const r = await fetch('http://127.0.0.1:8000/api/v1/health'); return r.status; }
            catch (e) { return 'blocked'; }
        }"""
    )
    assert status in (403, "blocked")
    assert any(r.host == "127.0.0.1" for r in shop.net.refusals)


async def test_password_fields_are_never_typed_into(server: FixtureServer) -> None:
    async with browser_on(server, "shop.fixture.test") as browser:
        await browser.goto("http://shop.fixture.test/")  # set_content keeps this address
        await browser.page.set_content(
            '<label for="p">Password</label><input id="p" type="password">'
            '<label for="n">Name</label><input id="n">'
        )
        await browser.read()
        assert (await browser.type(number_of(browser, "textbox", "Password"), "x")).status == (
            "refused"
        )
        assert (await browser.type(number_of(browser, "textbox", "Name"), "Ravi")).ok


async def test_tabs_and_lists(server: FixtureServer) -> None:
    async with browser_on(server, "plans.fixture.test", "bus.fixture.test") as browser:
        await browser.goto("http://plans.fixture.test/")
        await browser.read()
        assert (await browser.click(number_of(browser, "tab", "Data plans"))).ok
        assert "₹299" in (await browser.read()).text
        await browser.goto(
            "http://bus.fixture.test/results?from=Ahmedabad&to=Mumbai&date=2026-12-20"
        )
        await browser.read()
        assert (
            await browser.select(number_of(browser, "combobox", "Sort by"), "Price: low to high")
        ).ok
        text = (await browser.read()).text
        assert text.index("Patel Tours") < text.index("Neeta Travels")


async def test_the_agent_runs_a_scripted_lookup(server: FixtureServer) -> None:
    client = FakeClient()
    client.queue(
        fake_tool_turn(("look", {})),
        fake_tool_turn(("extract", {"answer": {"price": "₹1,999"}})),
    )
    job = BrowseJob(
        "Price of the gift box",
        ("offers.fixture.test",),
        {"price": "The price"},
        start_url="http://offers.fixture.test/",
    )
    async with browser_on(server, "offers.fixture.test") as browser:
        result = await BrowserAgent(client, "fake").run(job, browser)
    assert result.status == "done" and result.answer == {"price": "₹1,999"}
    assert result.model_calls == 2
    assert [s.action for s in result.steps] == ["goto", "look", "extract"]
    # The second call carried the screenshot the agent asked for.
    assert client.calls[1].messages[0].images and not client.calls[0].messages[0].images


async def test_the_agent_stops_at_its_limits(server: FixtureServer) -> None:
    from app.browser.sub_agent import Limits

    client = FakeClient()
    client.queue(*[fake_tool_turn(("scroll", {"direction": "down"})) for _ in range(5)])
    job = BrowseJob("x", ("shop.fixture.test",), {"a": "b"}, start_url="http://shop.fixture.test/")
    async with browser_on(server, "shop.fixture.test") as browser:
        result = await BrowserAgent(client, "fake", limits=Limits(max_calls=3)).run(job, browser)
    assert result.status == "limit" and result.model_calls == 3


async def test_an_overloaded_model_is_asked_again(server: FixtureServer) -> None:
    from app.integrations.gemini_client import GeminiIntegrationError

    client = FakeClient()
    client.queue(
        GeminiIntegrationError("Deadline expired", status_code=504),
        fake_tool_turn(("extract", {"answer": {"price": "₹1,999"}})),
    )
    job = BrowseJob("Price", ("offers.fixture.test",), {"price": "p"},
                    start_url="http://offers.fixture.test/")  # fmt: skip
    async with browser_on(server, "offers.fixture.test") as browser:
        result = await BrowserAgent(client, "fake", wait_scale=0).run(job, browser)
    assert result.status == "done" and result.model_calls == 1


async def test_a_scroll_that_moves_nothing_says_so_and_repeats_are_flagged(
    server: FixtureServer,
) -> None:
    client = FakeClient()
    client.queue(
        *[fake_tool_turn(("scroll", {"direction": "down"})) for _ in range(3)],
        fake_tool_turn(("give_up", {"reason": "not here"})),
    )
    job = BrowseJob("x", ("track.fixture.test",), {"a": "b"},
                    start_url="http://track.fixture.test/")  # fmt: skip
    async with browser_on(server, "track.fixture.test") as browser:
        result = await BrowserAgent(client, "fake").run(job, browser)
    assert result.steps[1].note == "Nothing moved: this is the bottom of the page."
    assert "changed nothing" in (client.calls[3].messages[0].content or "")
    assert "changed nothing" not in (client.calls[2].messages[0].content or "")
