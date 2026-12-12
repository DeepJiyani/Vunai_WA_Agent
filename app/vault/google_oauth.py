"""Google sign-in (Phase 7): the OAuth 2.0 web flow with plain ``httpx``.

Four endpoints: Google's consent page, the token exchange, the token refresh and the
revocation. The tokens are kept in the vault as one JSON value; none of them is ever
logged, put in a tool's output or shown to the model.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx

from app.core.config import Settings
from app.core.logging import get_logger
from app.vault.links import STATE_PATH

logger = get_logger("vault.google")

SCOPES = (
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.send",
)
REFRESH_MARGIN_S = 300  # an access token this close to its end is refreshed first
TIMEOUT_S = 15.0


class GoogleError(Exception):
    """Google could not be reached or refused for a reason other than the sign-in."""


class GoogleDisconnected(Exception):
    """The sign-in is gone: expired after 7 days in testing mode, or withdrawn at Google."""


@dataclass(frozen=True)
class Tokens:
    access_token: str
    refresh_token: str
    expires_at: float  # epoch seconds
    scopes: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        return {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": self.expires_at,
            "scopes": list(self.scopes),
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Tokens:
        return cls(
            access_token=str(data["access_token"]),
            refresh_token=str(data["refresh_token"]),
            expires_at=float(data["expires_at"]),
            scopes=tuple(data.get("scopes") or ()),
        )

    def fresh(self, now: float | None = None) -> bool:
        return (now or time.time()) < self.expires_at - REFRESH_MARGIN_S

    def __repr__(self) -> str:  # never show a token
        return f"Tokens(expires_at={self.expires_at}, scopes={len(self.scopes)})"


def redirect_uri(settings: Settings) -> str:
    return settings.PUBLIC_BASE_URL.rstrip("/") + STATE_PATH


def consent_url(settings: Settings, state: str) -> str:
    """Where the page's button sends the user: Google's own sign-in and consent page."""
    query = {
        "client_id": settings.GOOGLE_CLIENT_ID,
        "redirect_uri": redirect_uri(settings),
        "response_type": "code",
        "scope": " ".join(SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "false",
        "state": state,
    }
    return f"{settings.GOOGLE_AUTH_URL}?{urlencode(query)}"


async def _token_call(
    http: httpx.AsyncClient, settings: Settings, form: dict[str, str]
) -> dict[str, Any]:
    try:
        response = await http.post(settings.GOOGLE_TOKEN_URL, data=form, timeout=TIMEOUT_S)
    except httpx.HTTPError as exc:
        raise GoogleError(f"token endpoint unreachable ({type(exc).__name__})") from exc
    try:
        data = response.json()
    except ValueError:
        data = {}
    if response.status_code == 400 and data.get("error") == "invalid_grant":
        raise GoogleDisconnected()
    if response.status_code != 200 or "access_token" not in data:
        raise GoogleError(f"token endpoint answered {response.status_code} {data.get('error', '')}")
    return data


async def exchange(http: httpx.AsyncClient, settings: Settings, code: str) -> Tokens:
    """The callback's code for tokens. Google must give a refresh token, else nothing works
    after an hour."""
    data = await _token_call(
        http,
        settings,
        {
            "code": code,
            "client_id": settings.GOOGLE_CLIENT_ID,
            "client_secret": settings.GOOGLE_CLIENT_SECRET,
            "redirect_uri": redirect_uri(settings),
            "grant_type": "authorization_code",
        },
    )
    if not data.get("refresh_token"):
        raise GoogleError("no refresh token in the answer")
    granted = tuple(str(data.get("scope", "")).split())
    missing = [s for s in SCOPES if s not in granted]
    if missing:
        raise GoogleError(f"{len(missing)} permission(s) not granted")
    return Tokens(
        access_token=data["access_token"],
        refresh_token=data["refresh_token"],
        expires_at=time.time() + float(data.get("expires_in", 3600)),
        scopes=granted,
    )


async def refresh(http: httpx.AsyncClient, settings: Settings, tokens: Tokens) -> Tokens:
    """A new access token. Raises GoogleDisconnected on ``invalid_grant``."""
    data = await _token_call(
        http,
        settings,
        {
            "refresh_token": tokens.refresh_token,
            "client_id": settings.GOOGLE_CLIENT_ID,
            "client_secret": settings.GOOGLE_CLIENT_SECRET,
            "grant_type": "refresh_token",
        },
    )
    return Tokens(
        access_token=data["access_token"],
        refresh_token=data.get("refresh_token") or tokens.refresh_token,
        expires_at=time.time() + float(data.get("expires_in", 3600)),
        scopes=tuple(str(data.get("scope", "")).split()) or tokens.scopes,
    )


async def revoke(http: httpx.AsyncClient, settings: Settings, tokens: Tokens) -> bool:
    """Withdraw the access at Google. Best effort: False if Google did not confirm."""
    try:
        response = await http.post(
            settings.GOOGLE_REVOKE_URL, data={"token": tokens.refresh_token}, timeout=TIMEOUT_S
        )
    except httpx.HTTPError as exc:
        logger.warning("Google revoke failed: %s", type(exc).__name__)
        return False
    if response.status_code != 200:
        logger.warning("Google revoke answered %s", response.status_code)
    return response.status_code == 200


async def account_address(http: httpx.AsyncClient, settings: Settings, tokens: Tokens) -> str:
    """The signed-in Gmail address (Gmail's profile; no extra permission needed)."""
    try:
        response = await http.get(
            f"{settings.GOOGLE_API_BASE}/gmail/v1/users/me/profile",
            headers={"Authorization": f"Bearer {tokens.access_token}"},
            timeout=TIMEOUT_S,
        )
    except httpx.HTTPError as exc:
        raise GoogleError(f"profile unreachable ({type(exc).__name__})") from exc
    if response.status_code != 200:
        raise GoogleError(f"profile answered {response.status_code}")
    return str(response.json().get("emailAddress", ""))
