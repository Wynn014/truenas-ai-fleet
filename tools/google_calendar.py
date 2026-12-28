"""Google Calendar hook (read-only).

Live mode uses either:
- GOOGLE_CALENDAR_ICS_URL (secret iCal .ics feed — free, no OAuth, never expires), or
- GOOGLE_ACCESS_TOKEN (Calendar API v3 bearer token).
Never creates, edits, or deletes events.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import icalendar
import recurring_ical_events

from config import Settings


class GoogleCalendarTool:
    name = "calendar"
    description = "List upcoming Google Calendar events (read-only). args: days (int, default 7)"

    def __init__(self, settings: Settings) -> None:
        self.s = settings

    def status(self) -> str:
        if self.s.google_calendar_ics_url or self.s.google_access_token:
            return "live"
        return "stub"

    async def run(self, days: int = 7, **_) -> str:
        if self.status() == "stub":
            return "[calendar stub] Set GOOGLE_CALENDAR_ICS_URL or GOOGLE_ACCESS_TOKEN for live events."
        if self.s.google_calendar_ics_url:
            return await self._run_ics(days=int(days))
        return await self._run_api(days=int(days))

    async def _run_ics(self, days: int) -> str:
        tz = ZoneInfo(self.s.tz)
        now = datetime.now(tz)
        end = now + timedelta(days=days)
        try:
            async with httpx.AsyncClient(timeout=20, follow_redirects=True) as client:
                r = await client.get(self.s.google_calendar_ics_url)
                r.raise_for_status()
                cal = icalendar.Calendar.from_ical(r.content)
        except Exception as exc:  # noqa: BLE001
            return f"[calendar error] {type(exc).__name__}: {exc}"

        events = recurring_ical_events.of(cal).between(now, end)
        parsed = []
        for ev in events:
            dtstart = ev.get("DTSTART")
            if not dtstart:
                continue
            dt = dtstart.dt
            if isinstance(dt, datetime):
                dt_local = dt.astimezone(tz) if dt.tzinfo else dt.replace(tzinfo=tz)
                sort_key = dt_local
                when = dt_local.strftime("%a %b %d, %I:%M %p")
            elif isinstance(dt, date):
                sort_key = datetime(dt.year, dt.month, dt.day, tzinfo=tz)
                when = dt.strftime("%a %b %d (all day)")
            else:
                continue
            summary = str(ev.get("SUMMARY", "(no title)"))
            loc = str(ev.get("LOCATION", "")).strip()
            line = f"- {when}: {summary}" + (f" ({loc})" if loc else "")
            parsed.append((sort_key, line))

        parsed.sort(key=lambda x: x[0])
        if not parsed:
            return f"No events in the next {days} days."
        return "\n".join(line for _, line in parsed[:30])

    async def _run_api(self, days: int) -> str:
        now = datetime.now(timezone.utc)
        params = {
            "timeMin": now.isoformat(),
            "timeMax": (now + timedelta(days=days)).isoformat(),
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": "25",
        }
        url = f"https://www.googleapis.com/calendar/v3/calendars/{self.s.google_calendar_id}/events"
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                r = await client.get(
                    url, params=params, headers={"Authorization": f"Bearer {self.s.google_access_token}"}
                )
                r.raise_for_status()
                items = r.json().get("items", [])
        except Exception as exc:  # noqa: BLE001
            return f"[calendar error] {type(exc).__name__}: {exc}"
        if not items:
            return f"No events in the next {days} days."
        lines = []
        for ev in items:
            start = ev.get("start", {})
            when = start.get("dateTime") or start.get("date") or "?"
            lines.append(f"- {when}: {ev.get('summary', '(no title)')}")
        return "\n".join(lines)
