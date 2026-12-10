"""Which links the assistant will open and which addresses count as the public internet."""

import pytest

from app.web.addresses import find_urls, ip_literal, is_public_ip, normalize_url

# --- normalize_url -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("https://example.com", "https://example.com/"),
        ("  HTTPS://Example.COM/News?id=5&Lang=GU  ", "https://example.com/News?id=5&Lang=GU"),
        ("http://example.com:80/a", "http://example.com/a"),
        ("https://example.com:443/a", "https://example.com/a"),
        ("http://example.com:443/a", "http://example.com:443/a"),
        ("https://example.com/a#section-2", "https://example.com/a"),
        ("https://example.com/a%20b?q=%E0%AA%A8", "https://example.com/a%20b?q=%E0%AA%A8"),
        ("https://ગુજરાત.example/સમાચાર", "https://xn--2dcky1czdp.example/સમાચાર"),
        ("http://[2606:4700::6810:84E5]/", "http://[2606:4700::6810:84e5]/"),
        ("http://93.184.215.14/path", "http://93.184.215.14/path"),
    ],
)
def test_normalize_url_accepts_and_tidies(given: str, expected: str) -> None:
    assert normalize_url(given) == expected


@pytest.mark.parametrize(
    "given",
    [
        "",
        "   ",
        "example.com",
        "//example.com/",
        "ftp://example.com/file.txt",
        "file:///C:/Windows/win.ini",
        "javascript:alert(1)",
        "data:text/html,<p>hi</p>",
        "https://user@example.com/",
        "https://user:secret@example.com/",
        "http://example.com@127.0.0.1/",
        "http://example.com:8080/",
        "http://example.com:22/",
        "http://example.com:0/",
        "http://example.com:notaport/",
        "http:///path-without-host",
        "http://exa mple.com/",
        "http://example.com/a\nb",
        "http://[::1/",
        "http://[fe80::1%25eth0]/",
        "http://bad_host!.com/",
        "https://example.com/" + "a" * 2000,
    ],
)
def test_normalize_url_refuses(given: str) -> None:
    assert normalize_url(given) is None


def test_long_url_within_the_limit_is_kept() -> None:
    url = "https://example.com/" + "a" * (2000 - len("https://example.com/"))
    assert normalize_url(url) == url


# --- find_urls ---------------------------------------------------------------------


def test_find_urls_strips_sentence_punctuation() -> None:
    text = (
        "See https://example.com/a. Also (https://example.com/b), "
        "and https://example.com/c! Is it https://example.com/d? "
        "Quote 'https://example.com/e' or \"https://example.com/f\"; "
        "list [https://example.com/g] <https://example.com/h>: done"
    )
    assert find_urls(text) == [f"https://example.com/{c}" for c in "abcdefgh"]


def test_find_urls_keeps_brackets_that_belong_to_the_link() -> None:
    text = "Read https://en.wikipedia.org/wiki/Python_(programming_language)."
    assert find_urls(text) == ["https://en.wikipedia.org/wiki/Python_(programming_language)"]


def test_find_urls_in_gujarati_and_hindi_text() -> None:
    gujarati = "આ સમાચાર જુઓ https://sandesh.example/news/123 અને મને કહો."
    hindi = "यह खबर पढ़ें: https://khabar.example/delhi?id=7। धन्यवाद"
    danda_double = "लिंक http://khabar.example/x॥"
    assert find_urls(gujarati) == ["https://sandesh.example/news/123"]
    assert find_urls(hindi) == ["https://khabar.example/delhi?id=7"]
    assert find_urls(danda_double) == ["http://khabar.example/x"]


def test_find_urls_keeps_order_and_drops_repeats() -> None:
    text = "https://b.example/ then https://a.example/ and again https://b.example/."
    assert find_urls(text) == ["https://b.example/", "https://a.example/"]


def test_find_urls_is_case_insensitive_and_returns_links_as_written() -> None:
    assert find_urls("Go to HTTPS://Example.com/X now") == ["HTTPS://Example.com/X"]


def test_find_urls_ignores_other_schemes_and_bare_prefixes() -> None:
    assert find_urls("ftp://example.com/ and www.example.com and https:// alone") == []


# --- ip_literal --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", "127.0.0.1"),
        ("2130706433", "127.0.0.1"),
        ("0x7f.0.0.1", "127.0.0.1"),
        ("0x7f000001", "127.0.0.1"),
        ("0177.0.0.1", "127.0.0.1"),
        ("127.1", "127.0.0.1"),
        ("10.1.2", "10.1.0.2"),
        ("3232235777", "192.168.1.1"),
        ("::1", "::1"),
        ("[::ffff:127.0.0.1]", "::ffff:127.0.0.1"),
    ],
)
def test_ip_literal_reads_every_spelling(host: str, expected: str) -> None:
    assert ip_literal(host) == expected


@pytest.mark.parametrize(
    "host", ["example.com", "news.example", "1.2.3.4.5", "256.1.1.1", "4294967296", "1.2.x.4"]
)
def test_ip_literal_leaves_names_alone(host: str) -> None:
    assert ip_literal(host) is None


# --- is_public_ip ------------------------------------------------------------------


@pytest.mark.parametrize(
    "address",
    [
        "93.184.215.14",
        "8.8.8.8",
        "1.1.1.1",
        "100.63.255.255",  # just below carrier-grade NAT
        "100.128.0.0",  # just above it
        "172.15.255.255",
        "172.32.0.0",
        "2606:4700::6810:84e5",
        "2001:4860:4860::8888",
    ],
)
def test_public_addresses(address: str) -> None:
    assert is_public_ip(address)


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "127.255.255.254",
        "10.0.0.1",
        "10.255.255.255",
        "172.16.0.1",
        "172.31.255.255",
        "192.168.0.1",
        "192.168.255.255",
        "169.254.169.254",  # cloud metadata
        "169.254.0.1",
        "100.64.0.1",
        "100.127.255.255",
        "224.0.0.1",
        "239.255.255.250",
        "240.0.0.1",
        "255.255.255.255",
        "0.0.0.0",
        "0.1.2.3",
        "192.0.2.1",  # documentation range
        "198.18.0.1",  # benchmarking range
        "::",
        "::1",
        "fe80::1",
        "febf::1",
        "fc00::1",
        "fd12:3456:789a::1",
        "ff02::1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "::ffff:169.254.169.254",
        "::127.0.0.1",  # IPv4-compatible
        "64:ff9b::a00:1",  # NAT64 of 10.0.0.1
        "2002:7f00:1::",  # 6to4 of 127.0.0.1
        "2002:c0a8:101::1",  # 6to4 of 192.168.1.1
        "2001:0:4136:e378:8000:63bf:f5ff:fffe",  # Teredo, client 10.0.0.1
        "2001:db8::1",  # documentation range
        "fe80::1%3",
    ],
)
def test_private_and_special_addresses_are_refused(address: str) -> None:
    assert not is_public_ip(address)


def test_ipv4_mapped_public_address_is_judged_by_the_ipv4_inside() -> None:
    assert is_public_ip("::ffff:8.8.8.8")
    assert is_public_ip("2002:808:808::1")  # 6to4 of 8.8.8.8


@pytest.mark.parametrize("address", ["", "localhost", "example.com", "999.1.1.1", "1.2.3"])
def test_anything_that_is_not_an_address_is_refused(address: str) -> None:
    assert not is_public_ip(address)
