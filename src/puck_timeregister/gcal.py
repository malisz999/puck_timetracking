"""Google Calendar: one event per finished activity (breaks are not sent).

Events go to a secondary calendar chosen by name (default "Time tracking"), never to the
account's main calendar.
"""

from __future__ import annotations

import os
from pathlib import Path

from puck_timeregister.state import Entry

SCOPES = [
    "https://www.googleapis.com/auth/calendar.events",  # add events
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",  # find the calendar by name
]
DEFAULT_CALENDAR = "Time tracking"


class CalendarNotConfigured(Exception):
    pass


class GoogleCalendar:
    def __init__(self, credentials_path: Path, token_path: Path, calendar: str = DEFAULT_CALENDAR) -> None:
        self.credentials_path = credentials_path
        self.token_path = token_path
        self.calendar = calendar  # name or ID, as given
        self.calendar_id: str | None = None
        self.calendar_name: str | None = None
        self._service = None

    def connect(self) -> None:
        """Sign in (saved token, refresh, or browser), then find the calendar to write to."""
        from googleapiclient.discovery import build

        self._service = build("calendar", "v3", credentials=self._credentials(), cache_discovery=False)
        self._resolve()

    def _credentials(self):
        from google.auth.exceptions import RefreshError
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow

        creds = None
        if self.token_path.exists():
            creds = Credentials.from_authorized_user_file(str(self.token_path))
            if not set(SCOPES) <= set(creds.scopes or []):
                creds = None  # signed in before the app needed its current permissions

        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
                self._save_token(creds)
            except RefreshError:
                # Revoked, or expired: an app in "Testing" mode loses its sign-in after 7 days.
                creds = None

        if not (creds and creds.valid):
            if not self.credentials_path.exists():
                raise CalendarNotConfigured(
                    f"no OAuth client file at {self.credentials_path} (see README: Google Calendar setup)"
                )
            flow = InstalledAppFlow.from_client_secrets_file(str(self.credentials_path), SCOPES)
            creds = flow.run_local_server(port=0)
            granted = set(getattr(creds, "granted_scopes", None) or creds.scopes or [])
            missing = set(SCOPES) - granted
            if missing:
                raise CalendarNotConfigured(
                    "the Google sign-in did not allow everything the app needs; "
                    "run `puck-timeregister auth` again and tick every box"
                )
            self._save_token(creds)
        return creds

    def calendars(self) -> list[dict]:
        """Calendars this account can add events to."""
        if self._service is None:
            from googleapiclient.discovery import build

            self._service = build("calendar", "v3", credentials=self._credentials(), cache_discovery=False)
        found, page = [], None
        while True:
            reply = self._service.calendarList().list(minAccessRole="writer", pageToken=page).execute()
            found += reply.get("items", [])
            page = reply.get("nextPageToken")
            if not page:
                return found

    def _resolve(self) -> None:
        wanted = self.calendar.strip().lower()
        matches = [
            c
            for c in self.calendars()
            if wanted in (c["id"].lower(), c.get("summary", "").lower(), c.get("summaryOverride", "").lower())
        ]
        if not matches:
            raise CalendarNotConfigured(
                f"no calendar named '{self.calendar}' that you can add events to "
                "(see `puck-timeregister calendars`)"
            )
        if len(matches) > 1:
            ids = ", ".join(c["id"] for c in matches)
            raise CalendarNotConfigured(f"several calendars are named '{self.calendar}'; pass its ID instead: {ids}")
        chosen = matches[0]
        if chosen.get("primary"):
            raise CalendarNotConfigured("refusing to write activities to your main calendar; pick another one")
        self.calendar_id = chosen["id"]
        self.calendar_name = chosen.get("summaryOverride") or chosen.get("summary") or chosen["id"]

    def title(self) -> str:
        if self.calendar_id is None:
            self.connect()
        return self.calendar_name

    def add(self, entry: Entry) -> str:
        """Create the event and return its link. Blocking: call it from a worker thread."""
        from google.auth.exceptions import RefreshError

        if self.calendar_id is None:
            self.connect()
        body = {
            "summary": entry.title,
            "description": "Registered with puck-timeregister",
            "start": {"dateTime": entry.start.isoformat()},
            "end": {"dateTime": entry.end.isoformat()},
        }
        try:
            event = self._service.events().insert(calendarId=self.calendar_id, body=body).execute()
        except RefreshError:  # the sign-in expired while the app was running: sign in again, retry once
            self.connect()
            event = self._service.events().insert(calendarId=self.calendar_id, body=body).execute()
        return event.get("htmlLink", "")

    def _save_token(self, creds) -> None:
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        self.token_path.write_text(creds.to_json(), encoding="utf-8")
        os.chmod(self.token_path, 0o600)
