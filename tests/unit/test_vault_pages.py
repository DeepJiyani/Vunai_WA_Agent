"""Masks, site names, the pages' escaping, and the texts of the vault (Phase 7)."""

import pytest

from app.api.pages import site_of
from app.core.config import Settings
from app.vault import pages
from app.vault.google_oauth import SCOPES, Tokens, consent_url
from app.vault.links import token_hash
from app.vault.mask import mask_email, mask_phone, mask_username
from app.vault.texts import TEXTS


def test_masks_keep_only_enough_to_recognise_ones_own() -> None:
    assert mask_phone("919876543812") == "+91 98•••••812"
    assert mask_phone("9876543812") == "98•••••812"
    assert mask_phone(None) == "••••••"
    assert mask_email("ravi.shah@gmail.com") == "r•••@gmail.com"
    assert mask_email("nonsense") == "••••••"
    assert mask_username("ravi.shah") == "r•••h"
    assert mask_username("ab") == "•••"
    assert mask_username("a@b.com") == "a•••@b.com"


@pytest.mark.parametrize(
    ("typed", "site"),
    [
        ("https://www.irctc.co.in/nget/train-search", "irctc.co.in"),
        ("IRCTC.co.in", "irctc.co.in"),
        ("www.amazon.in", "amazon.in"),
        ("not a site", ""),
        ("localhost", ""),
    ],
)
def test_a_login_site_is_a_bare_host(typed: str, site: str) -> None:
    assert site_of(typed) == site


def test_pages_escape_what_they_show_and_carry_no_script() -> None:
    page = pages.login_page('tok"en', "+91 98•••", "en", site='<b>"x"</b>')
    assert "<b>" not in page and "&lt;b&gt;" in page and 'tok"en' not in page
    assert "<script" not in page
    assert "frame-ancestors 'none'" in pages.HEADERS["Content-Security-Policy"]


def test_the_consent_url_asks_for_exactly_the_four_permissions() -> None:
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        PUBLIC_BASE_URL="https://chat.example.test/",
        GOOGLE_CLIENT_ID="id",
    )
    url = consent_url(settings, "state-1")
    assert "redirect_uri=https%3A%2F%2Fchat.example.test%2Fconnect%2Fgoogle%2Fcallback" in url
    assert url.count("googleapis.com%2Fauth%2F") == len(SCOPES) == 4
    assert "prompt=consent" in url and "access_type=offline" in url


def test_tokens_never_show_in_their_repr() -> None:
    tokens = Tokens("access-abc", "refresh-xyz", 0.0, SCOPES)
    assert "abc" not in repr(tokens) and "xyz" not in repr(tokens)
    assert Tokens.from_json(tokens.to_json()) == tokens
    assert token_hash("a") != token_hash("b") and len(token_hash("a")) == 32


def test_every_vault_text_is_in_all_three_languages() -> None:
    for key, by_language in TEXTS.items():
        assert set(by_language) == {"en", "gu", "hi"}, key
    for key in ("button_yes", "button_no", "button_undo"):
        assert all(len(t) <= 20 for t in TEXTS[key].values()), key  # Meta's button limit
