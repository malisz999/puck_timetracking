"""Plain-text time log with the newest entry on the first line."""

from __future__ import annotations

import os
import re
from datetime import timedelta
from pathlib import Path

from puck_timeregister.state import DEFAULT_ACTIVITY_NAME, Entry, Kind

WORK_NAME = re.compile(r"  WORK   (.+)$")


def format_duration(d: timedelta) -> str:
    total = max(0, int(d.total_seconds()))
    hours, rest = divmod(total, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}"


def format_entry(entry: Entry) -> str:
    start = entry.start.strftime("%Y-%m-%d %H:%M:%S")
    if entry.end.date() == entry.start.date():
        end = entry.end.strftime("%H:%M:%S")
    else:
        end = entry.end.strftime("%Y-%m-%d %H:%M:%S")
    kind = "BREAK" if entry.kind is Kind.BREAK else "WORK "
    label = "" if entry.kind is Kind.BREAK else entry.title
    return f"{start} - {end}  {format_duration(entry.duration):>8}  {kind}  {label}".rstrip()


class TimeLog:
    def __init__(self, path: Path) -> None:
        self.path = path

    def add(self, entry: Entry) -> str:
        """Put the entry on top, with a blank line before the previous day's entries."""
        line = format_entry(entry)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        old = self.path.read_text(encoding="utf-8") if self.path.exists() else ""

        top = next((l for l in old.splitlines() if l.strip()), "")
        new_day = top and not top.startswith(entry.start.strftime("%Y-%m-%d"))
        text = line + "\n" + ("\n" if new_day else "") + old

        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, self.path)
        return line

    def recent_activities(self, limit: int = 20) -> list[str]:
        """Latest activity names, newest first, without repeats (ignoring case) or the default name."""
        if not self.path.exists():
            return []
        names: list[str] = []
        seen = {DEFAULT_ACTIVITY_NAME}
        with self.path.open(encoding="utf-8") as log:
            for line in log:
                match = WORK_NAME.search(line.rstrip("\n"))
                if not match:
                    continue
                name = match.group(1).strip()
                if name.lower() in seen:
                    continue
                seen.add(name.lower())
                names.append(name)
                if len(names) >= limit:
                    break
        return names
