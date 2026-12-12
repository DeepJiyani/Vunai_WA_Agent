"""Rules about where the browser may go and what it may touch (Phase 8).

These are checked by code, never taken from the model:

- a run's pages stay on its allowed sites (``amazon.in`` allows ``www.amazon.in``);
- a click whose label looks like buying, paying, booking, submitting or signing in is
  refused, in English, Gujarati and Hindi;
- password and payment fields are never typed into.

The network guard (``net_filter.py``) and the form rule in ``actions.py`` are the first
layer; the click words here are the second.
"""

import re
from collections.abc import Iterable, Mapping
from urllib.parse import urlsplit

_SITE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")

# English, matched as whole words so that "Bookings" or "Facebook" are not caught.
_COMMIT_EN = re.compile(
    r"\b("
    r"buy|buy now|purchase|pay|pay now|payment|proceed to pay|place order|order now|"
    r"checkout|check out|proceed to checkout|add to cart|add to bag|add to basket|"
    r"book|book now|reserve|confirm|confirm booking|submit|sign in|sign up|log in|"
    r"login|register|subscribe|recharge now|donate|send|delete|remove"
    r")\b",
    re.IGNORECASE,
)
# Gujarati and Hindi have no word boundaries that \b understands; these are matched as
# parts of the label.
_COMMIT_INDIC = (
    # Gujarati
    "ખરીદ",
    "ચૂકવ",
    "ચુકવ",
    "ઓર્ડર કર",
    "બુક કર",
    "પુષ્ટિ",
    "સબમિટ",
    "કાર્ટમાં ઉમેર",
    "લૉગ ઇન",
    "લોગ ઇન",
    "લોગિન",
    "સાઇન ઇન",
    "રિચાર્જ કર",
    # Hindi
    "खरीद",
    "ख़रीद",
    "भुगतान",
    "ऑर्डर कर",
    "बुक कर",
    "पुष्टि",
    "सबमिट",
    "कार्ट में जोड़",
    "लॉग इन",
    "लॉगिन",
    "साइन इन",
    "रिचार्ज कर",
)

# Fields whose value is a secret or a means of payment.
_SECRET_AUTOCOMPLETE = re.compile(r"^(current-|new-)?password$|^one-time-code$|^cc-", re.I)
# Whole name parts only, so "passenger", "groupid" or "shipping" are not caught; "_" and
# "-" count as separators ("user_password").
_SECRET_NAME = re.compile(
    r"(?<![a-z])("
    r"pass(word|wd)?|pwd|pin|otp|cvv|cvc|card.?(number|no|num)|ccnum|upi|vpa|"
    r"aadhaa?r|pan.?(no|number)"
    r")(?![a-z])",
    re.IGNORECASE,
)


def normal_site(text: str) -> str | None:
    """A site as a bare host name: ``https://www.RedBus.in/x`` -> ``redbus.in``.
    None when it is not a host name we accept."""
    raw = text.strip().lower()
    host = urlsplit(raw if "//" in raw else f"//{raw}").hostname or ""
    host = host.removeprefix("www.").rstrip(".")
    if not host or len(host) > 100 or not _SITE.match(host) or host.replace(".", "").isdigit():
        return None
    return host


def site_of_url(url: str) -> str | None:
    """The host of a page address, lower case, without ``www.``."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    return normal_site(parts.hostname or "")


def on_allowed_site(url: str, sites: Iterable[str]) -> bool:
    """True when the page is on one of the sites, or under one of them."""
    host = site_of_url(url)
    if host is None:
        return False
    return any(host == site or host.endswith("." + site) for site in sites)


def looks_committing(label: str) -> bool:
    """True when clicking something labelled like this may buy, pay, book, submit or
    sign in. Errs on the side of refusing."""
    text = " ".join(label.split())
    if not text:
        return False
    if _COMMIT_EN.search(text):
        return True
    return any(word in text for word in _COMMIT_INDIC)


def is_secret_field(attributes: Mapping[str, str | None]) -> bool:
    """True for a password, one-time-code or payment field, by its type, autocomplete
    hint, name, id or label."""
    if (attributes.get("type") or "").lower() == "password":
        return True
    if _SECRET_AUTOCOMPLETE.search(attributes.get("autocomplete") or ""):
        return True
    words = " ".join(
        attributes.get(key) or "" for key in ("name", "id", "label", "placeholder", "aria-label")
    )
    return bool(_SECRET_NAME.search(words))
