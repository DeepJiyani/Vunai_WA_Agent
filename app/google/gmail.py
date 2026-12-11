"""Gmail's REST API, the parts the tools use (Phase 7): search, read, draft, send.

Every message the bot writes carries a Message-ID made from the call's key, so after a
crash code can look in the Sent folder (or the drafts) for it instead of sending again.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from email.utils import format_datetime, getaddresses, parseaddr, parsedate_to_datetime
from typing import Any
from uuid import UUID

from app.google.api import GoogleApi, GoogleApiError
from app.web.extract import extract_text

MAX_TEXT_CHARS = 12_000  # one email's text as the firewall reads it
_HIDDEN = re.compile("[​-‏⁠-⁤﻿­]")  # zero-width and soft hyphen
ADDRESS = re.compile(r"^[^@\s<>,;\"]+@[^@\s<>,;\"]+\.[^@\s<>,;\"]+$")


def message_id(key: UUID) -> str:
    """The Message-ID of what one call writes."""
    return f"<{key.hex}@wa-agent.invalid>"


@dataclass(frozen=True)
class Email:
    id: str
    thread_id: str
    sender_name: str
    sender: str  # the address, lower case
    to: tuple[str, ...]
    subject: str
    sent_at: datetime | None
    message_id: str
    references: str
    text: str  # the body as plain text, hidden characters removed, capped

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> Email:
        payload = data.get("payload", {})
        headers = {
            str(h.get("name", "")).lower(): str(h.get("value", ""))
            for h in payload.get("headers", [])
        }
        name, address = parseaddr(headers.get("from", ""))
        try:
            sent_at = parsedate_to_datetime(headers["date"]) if headers.get("date") else None
        except (TypeError, ValueError):
            sent_at = None
        return cls(
            id=str(data.get("id", "")),
            thread_id=str(data.get("threadId", "")),
            sender_name=_clean(name)[:100],
            sender=address.lower(),
            to=tuple(a.lower() for _, a in getaddresses([headers.get("to", "")]) if a),
            subject=_clean(headers.get("subject", ""))[:200],
            sent_at=sent_at,
            message_id=headers.get("message-id", ""),
            references=headers.get("references", ""),
            text=body_text(payload),
        )


def body_text(payload: dict[str, Any]) -> str:
    """The email's text: its text/plain part, else its HTML as text."""
    plain = _part(payload, "text/plain")
    if plain is not None:
        text = plain
    else:
        html = _part(payload, "text/html")
        text = extract_text(html.encode(), "text/html", max_chars=MAX_TEXT_CHARS)[0] if html else ""
    return _clean(text)[:MAX_TEXT_CHARS]


def _part(payload: dict[str, Any], mime: str) -> str | None:
    if payload.get("mimeType") == mime and payload.get("body", {}).get("data"):
        return _decode(payload["body"]["data"])
    for part in payload.get("parts", []) or []:
        found = _part(part, mime)
        if found is not None:
            return found
    return None


def _decode(data: str) -> str:
    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    return raw.decode("utf-8", errors="replace")


def _clean(text: str) -> str:
    return _HIDDEN.sub("", text).strip()


def compose(
    *, key: UUID, to: str, subject: str, body: str, now: datetime,
    reply_to: Email | None = None,
) -> str:  # fmt: skip
    """The raw message, base64url, as Gmail takes it (Gmail sets the From line)."""
    message = EmailMessage()
    message["To"] = to
    message["Subject"] = subject
    message["Date"] = format_datetime(now)
    message["Message-ID"] = message_id(key)
    if reply_to is not None and reply_to.message_id:
        message["In-Reply-To"] = reply_to.message_id
        message["References"] = f"{reply_to.references} {reply_to.message_id}".strip()
    message.set_content(body)
    return base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")


class Gmail(GoogleApi):
    BASE = "/gmail/v1/users/me"

    async def address(self) -> str:
        data = await self.call("GET", f"{self.BASE}/profile")
        return str(data.get("emailAddress", ""))

    async def search(self, query: str, limit: int) -> list[Email]:
        data = await self.call(
            "GET", f"{self.BASE}/messages", params={"q": query, "maxResults": str(limit)}
        )
        found = [str(m["id"]) for m in data.get("messages", []) if m.get("id")]
        emails = [await self.get(i) for i in found[:limit]]
        return [e for e in emails if e is not None]

    async def get(self, email: str) -> Email | None:
        try:
            data = await self.call(
                "GET", f"{self.BASE}/messages/{email}", params={"format": "full"}
            )
        except GoogleApiError as exc:
            if exc.status in (400, 404):
                return None
            raise
        return Email.from_api(data)

    async def draft(self, raw: str, thread_id: str | None) -> str:
        message: dict[str, Any] = {"raw": raw}
        if thread_id:
            message["threadId"] = thread_id
        data = await self.call("POST", f"{self.BASE}/drafts", json={"message": message})
        return str(data.get("id", ""))

    async def send(self, raw: str, thread_id: str | None) -> str:
        body: dict[str, Any] = {"raw": raw}
        if thread_id:
            body["threadId"] = thread_id
        data = await self.call("POST", f"{self.BASE}/messages/send", json=body)
        return str(data.get("id", ""))

    async def written(self, key: UUID, where: str) -> str | None:
        """The ID of what the call with ``key`` wrote in ``where`` ("sent" or "drafts")."""
        query = f"rfc822msgid:{message_id(key)} in:{where}"
        data = await self.call(
            "GET", f"{self.BASE}/messages", params={"q": query, "includeSpamTrash": "true"}
        )
        found = data.get("messages", [])
        return str(found[0]["id"]) if found else None
