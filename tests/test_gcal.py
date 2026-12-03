from pathlib import Path

import pytest

from puck_timeregister.gcal import DEFAULT_CALENDAR, CalendarNotConfigured, GoogleCalendar

CALENDARS = [
    {"id": "me@example.com", "summary": "me@example.com", "primary": True},
    {"id": "abc@group.calendar.google.com", "summary": "Time tracking"},
    {"id": "def@group.calendar.google.com", "summary": "Family", "summaryOverride": "Home"},
]


def resolve(name: str, calendars=CALENDARS) -> GoogleCalendar:
    cal = GoogleCalendar(Path("unused"), Path("unused"), name)
    cal.calendars = lambda: calendars
    cal._resolve()
    return cal


def test_default_is_time_tracking():
    cal = resolve(DEFAULT_CALENDAR)
    assert cal.calendar_id == "abc@group.calendar.google.com"
    assert cal.calendar_name == "Time tracking"


def test_match_by_name_ignoring_case_by_own_name_or_by_id():
    assert resolve("time TRACKING").calendar_id == "abc@group.calendar.google.com"
    assert resolve("Home").calendar_id == "def@group.calendar.google.com"
    assert resolve("abc@group.calendar.google.com").calendar_name == "Time tracking"


def test_never_the_main_calendar():
    for name in ("me@example.com", "primary"):
        with pytest.raises(CalendarNotConfigured):
            resolve(name)


def test_missing_or_ambiguous_calendar_is_an_error():
    with pytest.raises(CalendarNotConfigured, match="no calendar named"):
        resolve("Work log")
    twice = CALENDARS + [{"id": "xyz@group.calendar.google.com", "summary": "Time tracking"}]
    with pytest.raises(CalendarNotConfigured, match="several"):
        resolve("Time tracking", twice)
