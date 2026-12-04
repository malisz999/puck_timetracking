"""Time-tracking state machine, driven by button gestures (number of quick presses).

    IDLE  --3-->  WORK                 start registering
    WORK  --1-->  WORK                 log the activity, start the next one
    WORK  --2-->  BREAK                log the activity, start a break
    WORK  --3-->  IDLE                 log the activity, stop registering
    BREAK --2-->  WORK                 log the break, start an activity
    BREAK --3-->  IDLE                 log the break, stop registering

Any other gesture is ignored.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum

DEFAULT_ACTIVITY_NAME = "work"


class Mode(str, Enum):
    IDLE = "idle"
    WORK = "work"
    BREAK = "break"


class Kind(str, Enum):
    ACTIVITY = "activity"
    BREAK = "break"


@dataclass(frozen=True)
class Entry:
    kind: Kind
    start: datetime
    end: datetime
    name: str | None = None

    @property
    def duration(self) -> timedelta:
        return self.end - self.start

    @property
    def title(self) -> str:
        if self.kind is Kind.BREAK:
            return "break"
        return self.name or DEFAULT_ACTIVITY_NAME


@dataclass(frozen=True)
class Outcome:
    finished: Entry | None = None  # entry that just ended and should be recorded
    mode: Mode | None = None       # new mode, when it changed
    ask_name: bool = False         # a new activity started: ask for its name


class Tracker:
    def __init__(self) -> None:
        self.mode = Mode.IDLE
        self._start: datetime | None = None
        self._name: str | None = None

    def snapshot(self) -> dict:
        """What is running, as plain data, to save and resume after an app restart."""
        return {
            "mode": self.mode.value,
            "start": self._start.isoformat() if self._start else None,
            "name": self._name,
        }

    @classmethod
    def restore(cls, data: dict) -> Tracker:
        tracker = cls()
        mode = Mode(data.get("mode", "idle"))
        if mode is not Mode.IDLE and data.get("start"):
            tracker.mode = mode
            tracker._start = datetime.fromisoformat(data["start"])
            tracker._name = data.get("name")
        return tracker

    @property
    def since(self) -> datetime | None:
        return self._start

    def gesture(self, clicks: int, now: datetime) -> Outcome:
        if self._start is not None and now < self._start:
            now = self._start  # a late-reported press can't end something before it began
        if self.mode is Mode.IDLE:
            if clicks == 3:
                self._begin(Mode.WORK, now)
                return Outcome(mode=Mode.WORK, ask_name=True)

        elif self.mode is Mode.WORK:
            if clicks == 1:
                done = self._finish(now)
                self._begin(Mode.WORK, now)
                return Outcome(finished=done, ask_name=True)
            if clicks == 2:
                done = self._finish(now)
                self._begin(Mode.BREAK, now)
                return Outcome(finished=done, mode=Mode.BREAK)
            if clicks == 3:
                return self.stop(now)

        elif self.mode is Mode.BREAK:
            if clicks == 2:
                done = self._finish(now)
                self._begin(Mode.WORK, now)
                return Outcome(finished=done, mode=Mode.WORK, ask_name=True)
            if clicks == 3:
                return self.stop(now)

        return Outcome()

    def stop(self, now: datetime) -> Outcome:
        """Stop registering, logging whatever is in progress."""
        if self.mode is Mode.IDLE:
            return Outcome()
        if now < self._start:
            now = self._start
        done = self._finish(now)
        self.mode = Mode.IDLE
        self._start = None
        return Outcome(finished=done, mode=Mode.IDLE)

    def set_name(self, text: str) -> bool:
        """Name the activity in progress. Empty text keeps the default name."""
        if self.mode is not Mode.WORK:
            return False
        self._name = text.strip() or None
        return True

    @property
    def current_title(self) -> str | None:
        if self.mode is Mode.WORK:
            return self._name or DEFAULT_ACTIVITY_NAME
        if self.mode is Mode.BREAK:
            return "break"
        return None

    def _begin(self, mode: Mode, now: datetime) -> None:
        self.mode = mode
        self._start = now
        self._name = None

    def _finish(self, now: datetime) -> Entry:
        assert self._start is not None
        kind = Kind.ACTIVITY if self.mode is Mode.WORK else Kind.BREAK
        return Entry(kind=kind, start=self._start, end=now, name=self._name)
