"""The two one-time-link pages as plain HTML, written by code: no scripts, no outside
assets, nothing the user typed is echoed back. Every value shown is escaped."""

from html import escape

from app.vault.texts import TextKey, text

HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "X-Robots-Tag": "noindex, nofollow",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; form-action 'self' "
        "https://accounts.google.com; frame-ancestors 'none'; base-uri 'none'"
    ),
}

_STYLE = (
    "body{font-family:system-ui,sans-serif;max-width:28rem;margin:2rem auto;padding:0 1rem;"
    "line-height:1.5;color:#1d1d1f}h1{font-size:1.4rem}label{display:block;margin-top:1rem}"
    "input{width:100%;padding:.6rem;font-size:1rem;box-sizing:border-box}"
    "button{margin-top:1.5rem;width:100%;padding:.8rem;font-size:1rem;border:0;"
    "border-radius:.5rem;background:#128c7e;color:#fff}.for{color:#555}"
)


def _page(title: str, body: str, language: str) -> str:
    lang = escape(language)
    return (
        f'<!DOCTYPE html><html lang="{lang}"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="robots" content="noindex,nofollow">'
        f"<title>{escape(title)}</title><style>{_STYLE}</style></head>"
        f"<body><h1>{escape(title)}</h1>{body}</body></html>"
    )


def message_page(key: TextKey, language: str, purpose: str = "login") -> str:
    """A page that only says something: invalid link, done, refused, error."""
    title = text("page_title_google" if purpose == "google" else "page_title_login", language)
    return _page(title, f"<p>{escape(text(key, language))}</p>", language)


def google_page(token: str, phone_masked: str, language: str) -> str:
    body = (
        f'<p class="for">{escape(text("page_for", language, phone=phone_masked))}</p>'
        f"<p>{escape(text('page_google_text', language))}</p>"
        f'<form method="post" action="/l/{escape(token)}">'
        f'<button type="submit">{escape(text("page_google_button", language))}</button>'
        "</form>"
    )
    return _page(text("page_title_google", language), body, language)


def login_page(token: str, phone_masked: str, language: str, site: str = "") -> str:
    def field(name: str, key: TextKey, kind: str, value: str = "", extra: str = "") -> str:
        return (
            f'<label for="{name}">{escape(text(key, language))}</label>'
            f'<input id="{name}" name="{name}" type="{kind}" value="{escape(value)}" '
            f'required maxlength="200" {extra}>'
        )

    body = (
        f'<p class="for">{escape(text("page_for", language, phone=phone_masked))}</p>'
        f"<p>{escape(text('page_login_text', language))}</p>"
        f'<form method="post" action="/l/{escape(token)}" autocomplete="off">'
        + field("site", "field_site", "text", site)
        + field("username", "field_username", "text", extra='autocapitalize="none"')
        + field("password", "field_password", "password", extra='autocomplete="new-password"')
        + f'<button type="submit">{escape(text("page_login_button", language))}</button>'
        "</form>"
    )
    return _page(text("page_title_login", language), body, language)
