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
from email.parser import BytesParser
from email.policy import default
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from app.vault.google_oauth import SCOPES

ADDRESS = "ravi.test@gmail.com"
# Search operators the stand-in does not filter on (Gmail would; the evals need not).
SKIPPED = {
    "is",
    "label",
    "category",
    "after",
    "before",
    "newer_than",
    "older_than",
    "newer",
    "older",
    "has",
}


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
    loose: bool = False  # evals: any word matches, and no match gives the whole inbox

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

    # --- Gmail ---

    def add_email(
        self, sender: str, subject: str, body: str, *, html: bool = False,
        date: str = "Thu, 10 Dec 2026 09:30:00 +0530",
    ) -> str:  # fmt: skip
        """An email in the inbox; ``sender`` as in a From line."""
        mime = "text/html" if html else "text/plain"
        email_id = secrets.token_hex(8)
        headers = {"From": sender, "To": self.address, "Subject": subject, "Date": date}
        headers["Message-ID"] = f"<{email_id}@mail.example>"
        self.emails.append(_api_message(email_id, headers, mime, body))
        return email_id

    def gmail(self, request: httpx.Request, path: str) -> httpx.Response:
        if path == "/messages" and request.method == "GET":
            params = request.url.params
            found = self._search(params.get("q", ""))[: int(params.get("maxResults", "100"))]
            return httpx.Response(200, json={"messages": [{"id": m["id"]} for m in found]})
        if path.startswith("/messages/") and request.method == "GET":
            wanted = path.removeprefix("/messages/")
            for message in [*self.emails, *self.sent, *self.drafts]:
                if message["id"] == wanted:
                    return httpx.Response(200, json=message)
            return httpx.Response(404, json={"error": {"code": 404}})
        if path in ("/drafts", "/messages/send") and request.method == "POST":
            body = json_of(request)
            raw = (body.get("message") or body)["raw"]
            message = from_raw(secrets.token_hex(8), raw)
            (self.drafts if path == "/drafts" else self.sent).append(message)
            return httpx.Response(200, json={"id": message["id"], "message": {"id": message["id"]}})
        return httpx.Response(404, json={"error": {"code": 404}})

    def _search(self, query: str) -> list[dict[str, Any]]:
        """Enough of Gmail's search for the tests: rfc822msgid, in:, from: and words."""
        pool = self.emails
        terms: list[str] = []
        msgid = None
        for term in query.replace('"', " ").replace("(", " ").replace(")", " ").split():
            if term == "OR" or term.split(":")[0] in SKIPPED:
                continue
            if term.startswith("in:"):
                pool = {"sent": self.sent, "drafts": self.drafts}.get(term[3:], self.emails)
            elif term.startswith("rfc822msgid:"):
                msgid = term.removeprefix("rfc822msgid:")
            elif term.startswith("from:"):
                terms.append(term)
            else:
                terms.append(term.lower())
        found = []
        for message in reversed(pool):
            headers = {h["name"].lower(): h["value"] for h in message["payload"]["headers"]}
            if msgid is not None and headers.get("message-id") != msgid:
                continue
            text = f"{headers.get('subject', '')} {_text_of(message)}".lower()
            hits = [
                t.removeprefix("from:") in headers.get("from", "").lower()
                if t.startswith("from:") else t.removeprefix("subject:") in text
                for t in terms
            ]  # fmt: skip
            if (any(hits) or not terms) if self.loose else all(hits):
                found.append(message)
        if self.loose and not found and msgid is None and pool is self.emails:
            return list(reversed(pool))
        return found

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


def _api_message(email_id: str, headers: dict[str, str], mime: str, body: str) -> dict[str, Any]:
    data = base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")
    return {
        "id": email_id,
        "threadId": f"t-{email_id}",
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [{"name": k, "value": v} for k, v in headers.items()],
            "parts": [{"mimeType": mime, "body": {"data": data}}],
        },
    }


def from_raw(email_id: str, raw: str) -> dict[str, Any]:
    parsed = BytesParser(policy=default).parsebytes(base64.urlsafe_b64decode(raw + "==="))
    headers = {k: str(v) for k, v in parsed.items()}
    part = parsed.get_body(preferencelist=("plain",))
    body = part.get_content() if part is not None else ""
    return _api_message(email_id, headers, "text/plain", body.rstrip("\n"))


def _text_of(message: dict[str, Any]) -> str:
    data = message["payload"]["parts"][0]["body"]["data"]
    return base64.urlsafe_b64decode(data + "===").decode()
