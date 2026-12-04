from datetime import datetime, timedelta, timezone

import pytest

from puck_timeregister.cli import App
from puck_timeregister.state import Mode, Tracker
from puck_timeregister.store import AlreadyRunning, StateFile, single_instance
from puck_timeregister.timelog import TimeLog

T0 = datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc)


def test_snapshot_round_trip():
    t = Tracker()
    t.gesture(3, T0)
    t.set_name("emails")
    back = Tracker.restore(t.snapshot())
    assert back.mode is Mode.WORK and back.since == T0
    assert back.gesture(1, T0 + timedelta(minutes=5)).finished.title == "emails"

    assert Tracker.restore({}).mode is Mode.IDLE
    assert Tracker.restore(Tracker().snapshot()).mode is Mode.IDLE


def test_press_reported_late_never_ends_before_the_start():
    t = Tracker()
    t.gesture(3, T0)
    done = t.gesture(2, T0 - timedelta(seconds=30)).finished
    assert done.duration == timedelta(0)
    assert t.stop(T0 - timedelta(seconds=10)).finished.duration == timedelta(0)


def make_app(tmp_path) -> App:
    return App(TimeLog(tmp_path / "timelog.txt"), None, None, StateFile(tmp_path / "state.json"))


def test_gesture_sent_twice_is_applied_once_even_after_restart(tmp_path):
    app = make_app(tmp_path)
    app._on_gesture(3, T0, gesture_id=7)
    app._on_gesture(3, T0 + timedelta(seconds=5), gesture_id=7)  # re-sent: ack was lost
    assert app.tracker.mode is Mode.WORK

    again = make_app(tmp_path)  # app restarted
    again._on_gesture(3, T0 + timedelta(seconds=9), gesture_id=7)
    assert again.tracker.mode is Mode.WORK
    assert not (tmp_path / "timelog.txt").exists()  # nothing was stopped and logged


def test_quitting_keeps_the_activity_running(tmp_path):
    app = make_app(tmp_path)
    app._on_gesture(3, T0, gesture_id=1)
    app._on_line("emails")

    resumed = make_app(tmp_path)
    assert resumed.tracker.mode is Mode.WORK and resumed.tracker.since == T0
    assert resumed.tracker.current_title == "emails"
    assert not resumed.awaiting_name

    resumed._on_gesture(2, T0 + timedelta(minutes=30), gesture_id=2)
    line = (tmp_path / "timelog.txt").read_text().splitlines()[0]
    assert "0:30:00  WORK   emails" in line


def test_offline_presses_keep_their_time(tmp_path):
    app = make_app(tmp_path)
    app._on_gesture(3, T0, gesture_id=1)
    app._on_gesture(2, T0 + timedelta(minutes=20), gesture_id=2)  # pressed away from the Mac
    app._on_gesture(2, T0 + timedelta(minutes=35), gesture_id=3)
    first, second = TimeLog(tmp_path / "timelog.txt").path.read_text().splitlines()[::-1]
    assert "0:20:00  WORK" in first
    assert "0:15:00  BREAK" in second


def test_only_one_app_at_a_time(tmp_path):
    with single_instance(tmp_path / "app.lock"):
        with pytest.raises(AlreadyRunning):
            single_instance(tmp_path / "app.lock")
    single_instance(tmp_path / "app.lock").close()  # free again once the first one quits
