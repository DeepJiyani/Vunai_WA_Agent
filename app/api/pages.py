"""The one-time-link pages (Phase 7): ``/l/<token>`` and Google's callback.

- GET shows the page and changes nothing, so a link preview cannot use the link up.
- POST is the page's button: it uses the link once. For Google it sends the user to
  Google's own sign-in page; for a login it seals the form in the vault.
- Google's callback stores the sign-in in the vault.
Either way the new item is pending until the user confirms it in WhatsApp.

Nothing typed on a page is logged or shown again. Every page carries headers that keep
it out of caches, frames and search engines.
"""

import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app.core.config import Settings
from app.core.logging import get_logger
from app.db.repos import links, users
from app.db.repos.links import Link
from app.vault import confirm, google_oauth, pages
from app.vault.google_oauth import GoogleDisconnected, GoogleError
from app.vault.links import STATE_PATH, token_hash
from app.vault.mask import mask_email, mask_phone, mask_username
from app.vault.service import Vault
from app.vault.texts import TextKey

logger = get_logger("api.pages")
router = APIRouter(include_in_schema=False)

MAX_FORM_BYTES = 4096
MAX_FIELD = 200
STATE_GRACE_MINUTES = 15  # time on Google's pages after the button was pressed


def _html(body: str, status: int = 200) -> HTMLResponse:
    return HTMLResponse(body, status_code=status, headers=pages.HEADERS)


def _message(
    key: TextKey, language: str, purpose: str = "login", status: int = 200
) -> HTMLResponse:
    return _html(pages.message_page(key, language, purpose), status)


def _parts(request: Request) -> tuple[Settings, Vault | None]:
    services = getattr(request.app.state, "services", None)
    return request.app.state.settings, services.vault if services is not None else None


@router.get("/l/{token}")
async def show_link(token: str, request: Request) -> Response:
    pool = request.app.state.pool
    async with pool.acquire() as conn:
        link = await links.find_open(conn, token_hash(token))
        user = await users.get(conn, link.user_id) if link else None
    if link is None or user is None:
        return _message("page_invalid", "en", status=410)
    phone = mask_phone(user.phone)
    if link.purpose == "google":
        return _html(pages.google_page(token, phone, link.language))
    return _html(pages.login_page(token, phone, link.language))


@router.post("/l/{token}")
async def use_link(token: str, request: Request) -> Response:
    settings, vault = _parts(request)
    pool = request.app.state.pool
    async with pool.acquire() as conn:
        link = await links.find_open(conn, token_hash(token))
    if link is None:
        return _message("page_invalid", "en", status=410)
    if vault is None:
        logger.error("A link page was used but VAULT_MASTER_KEY is not set")
        return _message("page_error", link.language, link.purpose, status=503)
    if link.purpose == "google":
        return await _start_google(settings, pool, token, link)
    return await _save_login(settings, vault, pool, token, link, await request.body())


async def _start_google(settings: Settings, pool, token: str, link: Link) -> Response:
    if not settings.GOOGLE_CLIENT_ID or not settings.GOOGLE_CLIENT_SECRET:
        logger.error("A Google link was used but the Google client is not set")
        return _message("page_error", link.language, "google", status=503)
    state = secrets.token_urlsafe(32)
    async with pool.acquire() as conn:
        used = await links.use(conn, token_hash(token), state_hash=_state_hash(state))
    if used is None:
        return _message("page_invalid", link.language, "google", status=410)
    return RedirectResponse(
        google_oauth.consent_url(settings, state), status_code=303, headers=pages.HEADERS
    )


def _state_hash(state: str) -> bytes:
    return hashlib.sha256(b"oauth-state|" + state.encode()).digest()


def _field(form: dict[str, list[str]], name: str) -> str:
    values = form.get(name) or [""]
    return values[0].strip()


def site_of(text: str) -> str:
    """A login's website as a bare host name: ``https://www.irctc.co.in/x`` -> ``irctc.co.in``."""
    raw = text.strip().lower()
    host = urlsplit(raw if "//" in raw else f"//{raw}").hostname or ""
    host = host.removeprefix("www.")
    return host if 3 <= len(host) <= 100 and "." in host else ""


async def _save_login(
    settings: Settings, vault: Vault, pool, token: str, link: Link, body: bytes
) -> Response:
    if len(body) > MAX_FORM_BYTES:
        return _message("page_error", link.language, status=413)
    form = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)
    site = site_of(_field(form, "site"))
    username, password = _field(form, "username"), _field(form, "password")
    if not site or not username or not password or max(len(username), len(password)) > MAX_FIELD:
        return _html(pages.login_page(token, "", link.language, site), status=400)
    expires = datetime.now(UTC) + timedelta(minutes=settings.CONFIRM_TTL_MINUTES)
    async with pool.acquire() as conn, conn.transaction():
        if await links.use(conn, token_hash(token)) is None:
            return _message("page_invalid", link.language, status=410)
        item = await vault.store_json(
            conn,
            value={"site": site, "username": username, "password": password},
            user_id=link.user_id,
            kind="site_login",
            label=f"{site}, {mask_username(username)}"[:120],
            expires_at=expires,
        )
        await confirm.ask(
            conn, user_id=link.user_id, item_id=item.id, minutes=settings.CONFIRM_TTL_MINUTES
        )
    logger.info("A login was saved for user %s and waits for confirmation", link.user_id)
    return _message("page_done", link.language)


@router.get(STATE_PATH)
async def google_callback(request: Request) -> Response:
    settings, vault = _parts(request)
    pool = request.app.state.pool
    state = request.query_params.get("state", "")
    async with pool.acquire() as conn:
        link = await links.take_state(
            conn, _state_hash(state), minutes=settings.LINK_TTL_MINUTES + STATE_GRACE_MINUTES
        ) if state else None  # fmt: skip
    if link is None:
        return _message("page_invalid", "en", "google", status=410)
    code = request.query_params.get("code")
    if request.query_params.get("error") or not code:
        return _message("page_google_refused", link.language, "google")
    if vault is None:
        return _message("page_error", link.language, "google", status=503)
    http = request.app.state.services.http
    try:
        tokens = await google_oauth.exchange(http, settings, code)
        address = await google_oauth.account_address(http, settings, tokens)
    except (GoogleError, GoogleDisconnected) as exc:
        logger.warning("Google sign-in failed for user %s: %s", link.user_id, exc)
        return _message("page_error", link.language, "google", status=502)
    expires = datetime.now(UTC) + timedelta(minutes=settings.CONFIRM_TTL_MINUTES)
    async with pool.acquire() as conn, conn.transaction():
        item = await vault.store_json(
            conn,
            value=tokens.to_json(),
            user_id=link.user_id,
            kind="google_token",
            label=mask_email(address),
            expires_at=expires,
        )
        await confirm.ask(
            conn, user_id=link.user_id, item_id=item.id, minutes=settings.CONFIRM_TTL_MINUTES
        )
    logger.info("A Google sign-in for user %s waits for confirmation", link.user_id)
    return _message("page_done", link.language, "google")
