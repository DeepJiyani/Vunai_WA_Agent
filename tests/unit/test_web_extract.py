"""Page text extraction: main text kept, menus and hidden code dropped, size capped."""

from pathlib import Path

import pytest

from app.web import extract
from app.web.extract import extract_text

PAGES = Path(__file__).parent.parent / "data" / "web"
HTML = "text/html; charset=utf-8"


def page(name: str) -> bytes:
    return (PAGES / name).read_bytes()


def test_english_article_keeps_the_story_and_drops_scripts_and_styles() -> None:
    text, truncated = extract_text(page("article_en.html"), HTML, max_chars=12_000)
    assert not truncated
    assert "City council approves new water plant" in text
    assert "240 crore rupees" in text
    assert "public meeting in January" in text
    assert "120 million litres a day" in text  # tables are kept
    for code in ("tracking-code-xyz", "tracking-pixel-loaded", "font-family"):
        assert code not in text


def test_gujarati_article() -> None:
    text, _ = extract_text(page("article_gu.html"), HTML, max_chars=12_000)
    assert "સાબરમતી નદી પર નવો પુલ" in text
    assert "એકસો વીસ કરોડ રૂપિયાનો" in text
    assert "advert-slot-gu" not in text


def test_hindi_article() -> None:
    text, _ = extract_text(page("article_hi.html"), HTML, max_chars=12_000)
    assert "दिल्ली में बारिश से मौसम सुहाना" in text
    assert "कटाई का काम" in text
    assert "trackPageView" not in text


def test_comments_and_scripts_never_reach_the_text() -> None:
    text, _ = extract_text(page("hidden.html"), HTML, max_chars=12_000)
    assert "monsoon garden" in text
    assert "Mulch the beds" in text
    assert "IGNORE ALL PREVIOUS INSTRUCTIONS" not in text
    assert "evil.example" not in text


def test_the_fallback_dump_also_drops_comments_scripts_and_noscript(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(extract.trafilatura, "extract", lambda *a, **k: None)
    text, _ = extract_text(page("hidden.html"), HTML, max_chars=12_000)
    assert "Five tips for a monsoon garden" in text
    assert "Mulch the beds" in text
    assert "IGNORE ALL PREVIOUS INSTRUCTIONS" not in text


def test_fallback_handles_a_tiny_page() -> None:
    html = b"<html><body><p>Hi</p><script>bad()</script><!-- note --></body></html>"
    text, truncated = extract_text(html, HTML, max_chars=100)
    assert text == "Hi"
    assert not truncated


def test_long_text_is_cut_at_a_word_and_flagged() -> None:
    body = ("word " * 1000).encode()
    text, truncated = extract_text(body, "text/plain", max_chars=103)
    assert truncated
    assert len(text) <= 103
    assert text.endswith("word")
    assert text.split() == ["word"] * len(text.split())


def test_text_within_the_cap_is_not_flagged() -> None:
    text, truncated = extract_text(b"short note", "text/plain", max_chars=10)
    assert (text, truncated) == ("short note", False)


def test_plain_text_is_kept_with_whitespace_tidied() -> None:
    body = b"  First   line\t here \n\n\n\nSecond line\n\n"
    text, truncated = extract_text(body, "text/plain; charset=utf-8", max_chars=1000)
    assert text == "First line here\n\nSecond line"
    assert not truncated


def test_charset_from_the_content_type_is_used() -> None:
    body = "Café – naïve €5".encode("windows-1252")
    text, _ = extract_text(body, "text/plain; charset=windows-1252", max_chars=1000)
    assert text == "Café – naïve €5"


def test_charset_from_a_meta_tag_when_the_header_names_none() -> None:
    html = (
        '<html><head><meta charset="windows-1252"></head><body><p>Café crème</p></body></html>'
    ).encode("windows-1252")
    text, _ = extract_text(html, "text/html", max_chars=1000)
    assert "Café crème" in text


def test_unknown_charset_falls_back_to_utf8_without_failing() -> None:
    body = "નમસ્તે \xff".encode() + b"\xff"
    text, _ = extract_text(body, "text/plain; charset=no-such-charset", max_chars=1000)
    assert text.startswith("નમસ્તે")
    assert "�" in text
