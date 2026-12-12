"""Where the browser may go and what it may touch (app/browser/sites.py)."""

import pytest

from app.browser.sites import (
    is_secret_field,
    looks_committing,
    normal_site,
    on_allowed_site,
    site_of_url,
)


@pytest.mark.parametrize(
    ("text", "site"),
    [
        ("amazon.in", "amazon.in"),
        ("https://www.RedBus.in/bus-tickets?x=1", "redbus.in"),
        ("www.ixigo.com", "ixigo.com"),
        ("jio.com.", "jio.com"),
        ("localhost", None),
        ("127.0.0.1", None),
        ("", None),
        ("not a site", None),
    ],
)
def test_sites_are_bare_host_names(text: str, site: str | None) -> None:
    assert normal_site(text) == site


def test_pages_stay_on_their_sites() -> None:
    sites = ["amazon.in", "redbus.in"]
    assert on_allowed_site("https://www.amazon.in/dp/B0X", sites)
    assert on_allowed_site("https://m.redbus.in/search", sites)
    assert not on_allowed_site("https://amazon.in.evil.com/", sites)
    assert not on_allowed_site("https://notamazon.in/", sites)
    assert not on_allowed_site("https://flipkart.com/", sites)
    assert not on_allowed_site("file:///etc/passwd", sites)
    assert not on_allowed_site("javascript:alert(1)", sites)
    assert site_of_url("http://[::1]/") is None


@pytest.mark.parametrize(
    "label",
    [
        "Buy Now",
        "Add to Cart",
        "PROCEED TO PAY",
        "Place order",
        "Book",
        "Confirm booking",
        "Submit",
        "Sign in",
        "Login",
        "હમણાં ખરીદો",
        "કાર્ટમાં ઉમેરો",
        "બુક કરો",
        "अभी ख़रीदें",
        "भुगतान करें",
        "कार्ट में जोड़ें",
        "लॉग इन करें",
    ],
)
def test_committing_clicks_are_caught_in_three_languages(label: str) -> None:
    assert looks_committing(label)


@pytest.mark.parametrize(
    "label",
    ["Search buses", "My Bookings", "Facebook", "Sort by price", "Next page", "બસ શોધો", "खोजें", ""],
)
def test_ordinary_clicks_are_allowed(label: str) -> None:
    assert not looks_committing(label)


@pytest.mark.parametrize(
    "attributes",
    [
        {"type": "password"},
        {"autocomplete": "cc-number"},
        {"autocomplete": "one-time-code"},
        {"name": "user_password"},
        {"id": "cvv"},
        {"name": "upi-id"},
        {"label": "Card number"},
        {"placeholder": "Enter OTP"},
    ],
)
def test_secret_fields_are_found(attributes: dict[str, str]) -> None:
    assert is_secret_field(attributes)


@pytest.mark.parametrize(
    "attributes",
    [
        {"type": "text", "name": "passengers"},
        {"name": "groupid"},
        {"name": "shipping_city"},
        {"label": "From", "placeholder": "Ahmedabad"},
        {"name": "pincode"},
        {},
    ],
)
def test_ordinary_fields_are_not_secret(attributes: dict[str, str]) -> None:
    assert not is_secret_field(attributes)


@pytest.mark.parametrize(
    ("text", "iso"),
    [
        ("2026-12-20", "2026-12-20"),
        ("20/12/2026", "2026-12-20"),
        ("12/20/2026", "2026-12-20"),
        ("05/06/2026", "2026-06-05"),  # day first, as in India
        ("20-12-2026", "2026-12-20"),
        ("20 December 2026", "2026-12-20"),
        ("December 20, 2026", "2026-12-20"),
        ("20 Dec 2026", "2026-12-20"),
        ("31/02/2026", None),
        ("tomorrow", None),
    ],
)
def test_dates_are_written_as_a_date_field_takes_them(text: str, iso: str | None) -> None:
    from app.browser.controller import iso_date

    assert iso_date(text) == iso
