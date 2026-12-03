from datetime import datetime, timedelta, timezone

from puck_timeregister.state import Kind, Mode, Tracker

T0 = datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc)


def at(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


def test_idle_ignores_everything_but_triple_press():
    t = Tracker()
    for clicks in (1, 2, 4):
        assert t.gesture(clicks, at(0)).mode is None
    assert t.mode is Mode.IDLE

    out = t.gesture(3, at(0))
    assert out.mode is Mode.WORK and out.ask_name and out.finished is None


def test_single_press_logs_activity_and_starts_next():
    t = Tracker()
    t.gesture(3, at(0))
    t.set_name("emails")

    out = t.gesture(1, at(30))
    assert out.finished.kind is Kind.ACTIVITY
    assert out.finished.title == "emails"
    assert out.finished.duration == timedelta(minutes=30)
    assert out.mode is None and out.ask_name
    assert t.mode is Mode.WORK

    out = t.gesture(1, at(45))
    assert out.finished.title == "work"  # unnamed
    assert out.finished.start == at(30)


def test_break_cycle():
    t = Tracker()
    t.gesture(3, at(0))

    out = t.gesture(2, at(60))
    assert out.finished.kind is Kind.ACTIVITY
    assert out.mode is Mode.BREAK and not out.ask_name

    assert t.gesture(1, at(65)).finished is None  # ignored during a break
    assert t.set_name("ignored") is False

    out = t.gesture(2, at(75))
    assert out.finished.kind is Kind.BREAK
    assert out.finished.duration == timedelta(minutes=15)
    assert out.mode is Mode.WORK and out.ask_name


def test_triple_press_stops_from_work_and_break():
    t = Tracker()
    t.gesture(3, at(0))
    out = t.gesture(3, at(10))
    assert out.finished.kind is Kind.ACTIVITY and out.mode is Mode.IDLE

    t.gesture(3, at(20))
    t.gesture(2, at(30))
    out = t.gesture(3, at(40))
    assert out.finished.kind is Kind.BREAK and out.mode is Mode.IDLE
    assert t.mode is Mode.IDLE


def test_stop_when_idle_is_a_no_op():
    t = Tracker()
    out = t.stop(at(0))
    assert out.finished is None and out.mode is None


def test_blank_name_falls_back_to_work():
    t = Tracker()
    t.gesture(3, at(0))
    t.set_name("   ")
    assert t.gesture(1, at(1)).finished.title == "work"
