"""The page reader (app/browser/reader.py) on snapshots as Playwright gives them."""

from typing import Any

from app.browser.reader import MAX_ITEMS, MAX_TEXT_CHARS, build_view

# aria_snapshot_json(mode="ai") of a small fixture shop, as Playwright 1.66 returned it.
SHOP: list[Any] = [
    {
        "role": "generic",
        "active": True,
        "ref": "e1",
        "children": [
            {"role": "heading", "name": "Fixture shop", "level": 1, "ref": "e2"},
            {
                "role": "generic",
                "ref": "e3",
                "children": [
                    {
                        "role": "generic",
                        "ref": "e4",
                        "children": [
                            "Find",
                            {
                                "role": "textbox",
                                "name": "Find",
                                "ref": "e5",
                                "placeholder": "Search products",
                            },
                        ],
                    },
                    {"role": "button", "name": "Search", "ref": "e6"},
                ],
            },
            {"role": "link", "name": "Phone X", "ref": "e7", "cursor": "pointer", "url": "p/1"},
            "₹12,999",
            {"role": "button", "name": "Buy Now", "ref": "e9"},
            {
                "role": "iframe",
                "ref": "e10",
                "baseURI": "http://shop.fixture.test/frame",
                "children": [
                    {
                        "role": "generic",
                        "ref": "f1e1",
                        "children": [
                            {"role": "paragraph", "ref": "f1e2", "text": "Delivery in 2 days"},
                            {"role": "link", "name": "Back", "ref": "f1e3", "url": "/"},
                        ],
                    }
                ],
            },
            {"role": "textbox", "name": "Password", "ref": "e11"},
            {
                "role": "combobox",
                "name": "Sort",
                "ref": "e12",
                "children": [
                    {"role": "option", "name": "Price", "selected": True},
                    {"role": "option", "name": "Rating"},
                ],
            },
            {"role": "generic", "ref": "e13", "cursor": "pointer", "text": "Show more"},
        ],
    }
]


def view():
    return build_view(SHOP, url="http://shop.fixture.test/", title="Shop")


def test_actionable_things_are_numbered_in_page_order() -> None:
    items = view().items
    assert [(i.number, i.role, i.name) for i in items] == [
        (1, "textbox", "Find"),
        (2, "button", "Search"),
        (3, "link", "Phone X"),
        (4, "button", "Buy Now"),
        (5, "link", "Back"),
        (6, "textbox", "Password"),
        (7, "combobox", "Sort"),
        (8, "clickable", "Show more"),
    ]
    assert view().refs[5] == "f1e3"  # inside the iframe


def test_items_carry_what_the_model_needs() -> None:
    v = view()
    find, sort = v.item(1), v.item(7)
    assert find is not None and find.line() == '[1] textbox "Find" (placeholder: Search products)'
    assert sort is not None and sort.value == "Price" and sort.options == ("Price", "Rating")
    link = v.item(3)
    assert link is not None and link.line() == '[3] link "Phone X" -> p/1'


def test_buy_buttons_and_password_fields_are_marked_not_allowed() -> None:
    v = view()
    buy, password, search = v.item(4), v.item(6), v.item(2)
    assert buy is not None and "buy" in buy.blocked
    assert password is not None and password.blocked == "password or payment field"
    assert search is not None and search.blocked == ""


def test_the_text_digest_keeps_headings_prices_and_frame_text() -> None:
    text = view().text
    assert "# Fixture shop" in text
    assert "₹12,999" in text
    assert "Delivery in 2 days" in text


def test_the_render_is_what_the_model_reads() -> None:
    rendered = view().render()
    assert rendered.startswith("Address: http://shop.fixture.test/\nTitle: Shop")
    assert '[4] button "Buy Now" (not allowed: it may buy, pay, book, submit or sign in)' in (
        rendered
    )


def test_long_pages_are_capped() -> None:
    links = [{"role": "link", "name": f"Item {i}", "ref": f"e{i}"} for i in range(100)]
    words = [f"line {i} " + "x" * 200 for i in range(100)]
    v = build_view([{"role": "list", "children": links + words}], url="u", title="t")
    assert len(v.items) == MAX_ITEMS and v.more_items == 100 - MAX_ITEMS
    assert len(v.text) <= MAX_TEXT_CHARS + 1
    assert "further down" in v.render()


def test_a_page_with_little_to_act_on_is_thin() -> None:
    v = build_view([{"role": "img", "name": "Map", "ref": "e1"}], url="u", title="t")
    assert v.thin and not v.items
