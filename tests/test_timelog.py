from datetime import datetime, timedelta, timezone

from puck_timeregister.state import Entry, Kind
from puck_timeregister.timelog import TimeLog, format_duration, format_entry

T0 = datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc)


def test_format_duration():
    assert format_duration(timedelta(seconds=5)) == "0:00:05"
    assert format_duration(timedelta(hours=2, minutes=3, seconds=4)) == "2:03:04"


def test_format_entry():
    work = Entry(Kind.ACTIVITY, T0, T0 + timedelta(minutes=45), "report")
    assert format_entry(work) == "2026-12-03 09:00:00 - 09:45:00   0:45:00  WORK   report"

    pause = Entry(Kind.BREAK, T0, T0 + timedelta(minutes=10))
    assert format_entry(pause) == "2026-12-03 09:00:00 - 09:10:00   0:10:00  BREAK"

    overnight = Entry(Kind.ACTIVITY, T0.replace(hour=23), T0.replace(hour=23) + timedelta(hours=2))
    assert "2026-12-04 01:00:00" in format_entry(overnight)


def test_newest_entry_is_first(tmp_path):
    log = TimeLog(tmp_path / "sub" / "timelog.txt")
    log.add(Entry(Kind.ACTIVITY, T0, T0 + timedelta(minutes=1), "first"))
    log.add(Entry(Kind.BREAK, T0 + timedelta(minutes=1), T0 + timedelta(minutes=2)))
    log.add(Entry(Kind.ACTIVITY, T0 + timedelta(minutes=2), T0 + timedelta(minutes=3), "third"))

    lines = log.path.read_text().splitlines()
    assert [line.split()[-1] for line in lines] == ["third", "BREAK", "first"]


def test_recent_activities(tmp_path):
    log = TimeLog(tmp_path / "timelog.txt")
    assert log.recent_activities() == []

    names = ["emails", "work", "Review", "emails", "review", "standup"]  # oldest first
    t = T0
    for name in names:
        log.add(Entry(Kind.ACTIVITY, t, t + timedelta(minutes=1), name))
        log.add(Entry(Kind.BREAK, t + timedelta(minutes=1), t + timedelta(minutes=2)))
        t += timedelta(days=1)  # also crosses the blank lines between days

    # newest first, no repeats (ignoring case), no default name, no breaks
    assert log.recent_activities() == ["standup", "review", "emails"]
    assert log.recent_activities(limit=2) == ["standup", "review"]


def test_blank_line_between_days(tmp_path):
    log = TimeLog(tmp_path / "timelog.txt")
    day1, day2 = T0, T0 + timedelta(days=1)
    log.add(Entry(Kind.ACTIVITY, day1, day1 + timedelta(minutes=1), "a"))
    log.add(Entry(Kind.ACTIVITY, day1 + timedelta(minutes=1), day1 + timedelta(minutes=2), "b"))
    log.add(Entry(Kind.ACTIVITY, day2, day2 + timedelta(minutes=1), "c"))
    log.add(Entry(Kind.BREAK, day2 + timedelta(minutes=1), day2 + timedelta(minutes=2)))

    assert log.path.read_text() == (
        "2026-12-04 09:01:00 - 09:02:00   0:01:00  BREAK\n"
        "2026-12-04 09:00:00 - 09:01:00   0:01:00  WORK   c\n"
        "\n"
        "2026-12-03 09:01:00 - 09:02:00   0:01:00  WORK   b\n"
        "2026-12-03 09:00:00 - 09:01:00   0:01:00  WORK   a\n"
    )
