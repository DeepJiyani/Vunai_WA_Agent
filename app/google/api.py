"""A Google API call with a user's access token (Phase 7). One retry on 401 (an access
token Google ended early) after a fresh one; the token never appears in a log or error."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import httpx

TIMEOUT_S = 15.0


class GoogleApiError(Exception):
    def __init__(self, status: int, reason: str = "") -> None:
        super().__init__(f"Google answered {status} {reason}".strip())
        self.status = status
        self.reason = reason


class GoogleApi:
    """``token(force)`` gives an access token; ``force`` asks for a refreshed one."""

    def __init__(
        self, http: httpx.AsyncClient, base: str, token: Callable[[bool], Awaitable[str]]
    ) -> None:
        self._http = http
        self._base = base.rstrip("/")
        self._token = token

    async def call(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        for attempt in (0, 1):
            token = await self._token(attempt == 1)
            try:
                response = await self._http.request(
                    method,
                    self._base + path,
                    params=params,
                    json=json,
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=TIMEOUT_S,
                )
            except httpx.HTTPError as exc:
                raise GoogleApiError(0, type(exc).__name__) from exc
            if response.status_code == 401 and attempt == 0:
                continue
            if response.status_code >= 400:
                reason = ""
                try:
                    error = response.json().get("error", {})
                    reason = str(error.get("status") or error.get("message") or "")[:80]
                except ValueError:
                    pass
                raise GoogleApiError(response.status_code, reason)
            if not response.content:
                return {}
            try:
                return response.json()
            except ValueError:
                return {}
        raise GoogleApiError(401)
