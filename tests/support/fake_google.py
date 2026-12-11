"""A stand-in for Google's sign-in, Calendar and Gmail, for tests and evals (Phase 7).

Served through ``httpx.MockTransport``: every request the code under test makes to a
Google address lands in ``handle``. Each test sees what was asked (``requests``) and
can make Google refuse (``expired``, ``fail_next``).
"""

from __future__ import annotations

import base64
import json
import secrets
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from app.vault.google_oauth import SCOPES

ADDRESS = "ravi.test@gmail.com"


@dataclass
class FakeGoogle:
    address: str = ADDRESS
    codes: dict[str, bool] = field(default_factory=dict)  # code -> used
    refresh_tokens: set[str] = field(default_factory=set)
    access_tokens: set[str] = field(default_factory=set)
    revoked: list[str] = field(default_factory=list)
    requests: list[httpx.Request] = field(default_factory=list)
    expired: bool = False  # every refresh answers invalid_grant (the 7-day end)
    expires_in: int = 3600
    events: dict[str, dict[str, Any]] = field(default_factory=dict)
    emails: list[dict[str, Any]] = field(default_factory=list)
    drafts: list[dict[str, Any]] = field(default_factory=list)
    sent: list[dict[str, Any]] = field(default_factory=list)
    fail_next: int = 0  # answer 500 to the next N API calls

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle))

    def new_code(self) -> str:
        code = secrets.token_urlsafe(8)
        self.codes[code] = False
        return code

    # --- the server ---

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = urlsplit(str(request.url)).path
        if path == "/token":
            return self._token(parse_qs(request.content.decode()))
        if path == "/revoke":
            self.revoked.append(parse_qs(request.content.decode())["token"][0])
            return httpx.Response(200, json={})
        auth = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if auth not in self.access_tokens:
            return httpx.Response(401, json={"error": {"code": 401, "status": "UNAUTHENTICATED"}})
        if self.fail_next > 0:
            self.fail_next -= 1
            return httpx.Response(500, json={"error": {"code": 500}})
        if path == "/gmail/v1/users/me/profile":
            return httpx.Response(200, json={"emailAddress": self.address})
        return self.api(request, path)

    def api(self, request: httpx.Request, path: str) -> httpx.Response:
        if path.startswith("/calendar/v3/"):
            return self._calendar(request, path.removeprefix("/calendar/v3"))
        if path.startswith("/gmail/v1/users/me/"):
            return self.gmail(request, path.removeprefix("/gmail/v1/users/me"))
        return httpx.Response(404, json={"error": {"code": 404}})

    def gmail(self, request: httpx.Request, path: str) -> httpx.Response:
        """Gmail (filled in by the Gmail build step)."""
        return httpx.Response(404, json={"error": {"code": 404}})

    # --- Calendar ---

    def add_event(
        self, title: str, start: str, end: str, *, own: bool = True, organizer: str = "",
        note: str = "", place: str = "", event_id: str | None = None,
    ) -> str:  # fmt: skip
        """An event already in the calendar; ``start``/``end`` in ISO form with an offset."""
        event_id = event_id or secrets.token_hex(8)
        self.events[event_id] = {
            "id": event_id, "status": "confirmed", "summary": title, "description": note,
            "location": place,
            "start": {"dateTime": start}, "end": {"dateTime": end},
            "organizer": {"self": own, "email": organizer or self.address},
        }  # fmt: skip
        return event_id

    def _calendar(self, request: httpx.Request, path: str) -> httpx.Response:
        events_path = "/calendars/primary/events"
        if path == events_path and request.method == "GET":
            params = request.url.params
            low, high = _when(params["timeMin"]), _when(params["timeMax"])
            items = [
                e for e in self.events.values()
                if e["status"] != "cancelled"
                and _when(e["start"]["dateTime"]) < high and _when(e["end"]["dateTime"]) > low
            ]  # fmt: skip
            items.sort(key=lambda e: _when(e["start"]["dateTime"]))
            return httpx.Response(200, json={"items": items})
        if path == events_path and request.method == "POST":
            body = json_of(request)
            event_id = body.get("id") or secrets.token_hex(8)
            if event_id in self.events:
                return httpx.Response(409, json={"error": {"code": 409, "status": "duplicate"}})
            body |= {
                "id": event_id,
                "status": "confirmed",
                "organizer": {"self": True, "email": self.address},
            }
            self.events[event_id] = body
            return httpx.Response(200, json=body)
        if path == "/freeBusy":
            body = json_of(request)
            low, high = _when(body["timeMin"]), _when(body["timeMax"])
            busy = [
                {"start": e["start"]["dateTime"], "end": e["end"]["dateTime"]}
                for e in self.events.values()
                if e["status"] != "cancelled"
                and _when(e["start"]["dateTime"]) < high and _when(e["end"]["dateTime"]) > low
            ]  # fmt: skip
            return httpx.Response(200, json={"calendars": {"primary": {"busy": busy}}})
        if path.startswith(events_path + "/"):
            event_id = path.removeprefix(events_path + "/")
            event = self.events.get(event_id)
            if event is None or event["status"] == "cancelled":
                return httpx.Response(404 if event is None else 410, json={"error": {"code": 404}})
            if request.method == "GET":
                return httpx.Response(200, json=event)
            if request.method == "PATCH":
                event |= json_of(request)
                return httpx.Response(200, json=event)
            if request.method == "DELETE":
                event["status"] = "cancelled"
                return httpx.Response(204)
        return httpx.Response(404, json={"error": {"code": 404}})

    def _token(self, form: dict[str, list[str]]) -> httpx.Response:
        grant = form.get("grant_type", [""])[0]
        if grant == "authorization_code":
            code = form.get("code", [""])[0]
            if self.codes.get(code) is not False:
                return httpx.Response(400, json={"error": "invalid_grant"})
            self.codes[code] = True
            refresh = f"refresh-{secrets.token_urlsafe(8)}"
            self.refresh_tokens.add(refresh)
            return self._access(refresh_token=refresh)
        if grant == "refresh_token":
            refresh = form.get("refresh_token", [""])[0]
            if self.expired or refresh not in self.refresh_tokens:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return self._access()
        return httpx.Response(400, json={"error": "unsupported_grant_type"})

    def _access(self, **extra: str) -> httpx.Response:
        access = f"access-{secrets.token_urlsafe(8)}"
        self.access_tokens.add(access)
        body = {"access_token": access, "expires_in": self.expires_in, "scope": " ".join(SCOPES)}
        return httpx.Response(200, json={**body, **extra})


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def json_of(request: httpx.Request) -> dict[str, Any]:
    return json.loads(request.content or b"{}")


def _when(text: str) -> datetime:
    return datetime.fromisoformat(text)
