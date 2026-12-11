"""Google Calendar's REST API, the parts the tools use (Phase 7). Primary calendar only.

An event the bot creates gets its ID from the tool call's key, so a call repeated after
a crash finds the same event (Calendar answers 409 to a second create with that ID).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from app.google.api import GoogleApi, GoogleApiError


def event_id(key: UUID) -> str:
    """A Calendar event ID from a call's key: base32hex (0-9, a-v), 32 characters."""
    return key.hex


@dataclass(frozen=True)
class Event:
    id: str
    title: str
    start: datetime | None  # None: an all-day event
    end: datetime | None
    day: str | None  # an all-day event's date, YYYY-MM-DD
    place: str
    note: str
    own: bool  # organised by the user; False: an invitation from someone else
    organizer: str

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> Event:
        start, end = data.get("start", {}), data.get("end", {})
        organizer = data.get("organizer", {})
        return cls(
            id=str(data.get("id", "")),
            title=str(data.get("summary", ""))[:200],
            start=_moment(start.get("dateTime")),
            end=_moment(end.get("dateTime")),
            day=start.get("date"),
            place=str(data.get("location", ""))[:200],
            note=str(data.get("description", ""))[:300],
            own=bool(organizer.get("self", True)),
            organizer=str(organizer.get("email", "")),
        )


def _moment(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None


def _body(
    *, title: str | None, start: datetime | None, end: datetime | None, timezone: str,
    place: str | None, note: str | None,
) -> dict[str, Any]:  # fmt: skip
    body: dict[str, Any] = {}
    if title is not None:
        body["summary"] = title
    if start is not None:
        body["start"] = {"dateTime": start.isoformat(), "timeZone": timezone}
    if end is not None:
        body["end"] = {"dateTime": end.isoformat(), "timeZone": timezone}
    if place is not None:
        body["location"] = place
    if note is not None:
        body["description"] = note
    return body


class Calendar(GoogleApi):
    BASE = "/calendar/v3"

    async def events(self, start: datetime, end: datetime, limit: int = 50) -> list[Event]:
        data = await self.call(
            "GET",
            f"{self.BASE}/calendars/primary/events",
            params={
                "timeMin": start.isoformat(),
                "timeMax": end.isoformat(),
                "singleEvents": "true",
                "orderBy": "startTime",
                "maxResults": str(limit),
            },
        )
        return [
            Event.from_api(item)
            for item in data.get("items", [])
            if item.get("status") != "cancelled"
        ]

    async def busy(self, start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
        data = await self.call(
            "POST",
            f"{self.BASE}/freeBusy",
            json={
                "timeMin": start.isoformat(),
                "timeMax": end.isoformat(),
                "items": [{"id": "primary"}],
            },
        )
        periods = data.get("calendars", {}).get("primary", {}).get("busy", [])
        return [
            (datetime.fromisoformat(p["start"]), datetime.fromisoformat(p["end"])) for p in periods
        ]

    async def get(self, event: str) -> Event | None:
        try:
            data = await self.call("GET", f"{self.BASE}/calendars/primary/events/{event}")
        except GoogleApiError as exc:
            if exc.status in (404, 410):
                return None
            raise
        return None if data.get("status") == "cancelled" else Event.from_api(data)

    async def create(
        self, *, key: UUID, title: str, start: datetime, end: datetime, timezone: str,
        place: str | None, note: str | None,
    ) -> Event:  # fmt: skip
        body = _body(title=title, start=start, end=end, timezone=timezone, place=place, note=note)
        body["id"] = event_id(key)
        try:
            data = await self.call("POST", f"{self.BASE}/calendars/primary/events", json=body)
        except GoogleApiError as exc:
            if exc.status != 409:
                raise
            found = await self.get(event_id(key))  # made by this call before a restart
            if found is None:
                raise
            return found
        return Event.from_api(data)

    async def update(
        self, event: str, *, title: str | None, start: datetime | None, end: datetime | None,
        timezone: str, place: str | None, note: str | None,
    ) -> Event:  # fmt: skip
        body = _body(title=title, start=start, end=end, timezone=timezone, place=place, note=note)
        data = await self.call("PATCH", f"{self.BASE}/calendars/primary/events/{event}", json=body)
        return Event.from_api(data)

    async def delete(self, event: str) -> bool:
        """False if it was already gone."""
        try:
            await self.call("DELETE", f"{self.BASE}/calendars/primary/events/{event}")
        except GoogleApiError as exc:
            if exc.status in (404, 410):
                return False
            raise
        return True
