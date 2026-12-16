"""Reminders and timers: reading times, the list, giving them when due, and the dashboard panel."""

from __future__ import annotations

import datetime as dt
import time
from pathlib import Path

import pytest

from jarvis import reminders as R
from jarvis.config import DEFAULTS
from jarvis.tools import ToolContext, build_registry

THU = dt.datetime(2026, 12, 17, 14, 30)  # a Thursday afternoon


@pytest.mark.parametrize("said, wanted", [
    ("in 10 minutes", "2026-12-17 14:40"), ("10 min", "2026-12-17 14:40"), ("in 2h", "2026-12-17 16:30"),
    ("in an hour and a half", "2026-12-17 16:00"), ("half an hour", "2026-12-17 15:00"), ("in 90 seconds", "2026-12-17 14:31"),
    ("18:30", "2026-12-17 18:30"), ("at 6:30 pm", "2026-12-17 18:30"), ("6pm", "2026-12-17 18:00"),
    ("9:00", "2026-12-18 09:00"),  # passed today: tomorrow
    ("noon", "2026-12-18 12:00"), ("tomorrow 7am", "2026-12-18 07:00"), ("tomorrow", "2026-12-18 09:00"),
    ("tonight", "2026-12-17 20:00"), ("friday 17:00", "2026-12-18 17:00"), ("on monday", "2026-12-21 09:00"),
    ("thursday 16:00", "2026-12-17 16:00"), ("thursday 9:00", "2026-12-24 09:00"), ("next thursday 16:00", "2026-12-24 16:00"),
    ("20.12 10:00", "2026-12-20 10:00"), ("20.12.2026", "2026-12-20 09:00"), ("december 20 9:00", "2026-12-20 09:00"),
    ("20 december at 8:15", "2026-12-20 08:15"), ("march 3", "2027-03-03 09:00"), ("2026-12-20 09:00", "2026-12-20 09:00"),
    ("2026-12-20", "2026-12-20 09:00"), ("9 o'clock tomorrow", None),
])
def test_times_are_read_the_way_people_say_them(said, wanted):
    if wanted is None:
        with pytest.raises(R.WhenError):
            R.when(said, THU)
        return
    assert R.when(said, THU).strftime("%Y-%m-%d %H:%M") == wanted


@pytest.mark.parametrize("bad", ["soon", "in a bit", "25:00", "31.02", "friday 25:00", ""])
def test_unreadable_times_say_how_to_give_them(bad):
    with pytest.raises(R.WhenError) as e:
        R.when(bad, THU)
    assert "Say" in str(e.value) or "real date" in str(e.value)


def test_when_is_said_plainly():
    assert R.say_when(dt.datetime(2026, 12, 17, 14, 40), THU) == "14:40 today (in 10 min)"
    assert R.say_when(dt.datetime(2026, 12, 18, 9, 0), THU) == "09:00 tomorrow (in 18 h)"
    assert R.say_when(dt.datetime(2026, 12, 21, 9, 0), THU) == "Monday 21 Dec at 09:00 (in 4 days)"


def test_list_due_repeat_and_late(tmp_path: Path):
    box = R.Reminders(tmp_path / "r.json")
    now = time.time()
    box.add(dt.datetime.fromtimestamp(now - 30), "take the pills")
    box.add(dt.datetime.fromtimestamp(now - 2 * 86400), "too old to matter")
    box.add(dt.datetime.fromtimestamp(now - 60), "stand up", repeat="daily")
    box.add(dt.datetime.fromtimestamp(now + 3600), "later")
    fired = box.due(now)
    assert sorted(r["text"] for r in fired) == ["stand up", "take the pills"]
    left = box.items()
    assert [r["text"] for r in left] == ["later", "stand up"]
    assert 0 < left[1]["at"] - now <= 86400  # the daily one moved to its next time
    assert box.due(now) == []  # given once only


def test_weekdays_skip_the_weekend():
    fri = dt.datetime(2026, 12, 18, 8, 0)
    assert R._next(fri, "weekdays") == dt.datetime(2026, 12, 21, 8, 0)
    assert R._next(fri, "weekly") == dt.datetime(2026, 12, 25, 8, 0)


def test_tools_set_list_and_cancel(tmp_path: Path):
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = ToolContext(workspace=ws, allowed_roots=[ws], data_dir=tmp_path / "data", cfg=DEFAULTS)
    reg = build_registry(DEFAULTS)
    assert {"remind_me", "set_timer", "reminders"} <= set(reg.tools)
    out = reg.get("remind_me").func(ctx, when="in 20 minutes", text="call the bank")
    assert out.startswith("Reminder set for ") and "(in 20 min)" in out and out.endswith("call the bank")
    assert reg.get("remind_me").func(ctx, when="in a bit", text="x").startswith("ERROR: I can't read")
    assert reg.get("remind_me").func(ctx, when="18:30", text=" ").startswith("ERROR: what should I remind")
    t = reg.get("set_timer").func(ctx, duration="10 minutes", label="")
    assert t.startswith("Timer set: 10 min, ends at")
    assert reg.get("set_timer").func(ctx, duration="5").startswith("Timer set: 5 min")
    assert reg.get("set_timer").func(ctx, duration="forever").startswith("ERROR")
    listed = reg.get("reminders").func(ctx)
    assert listed.splitlines()[0].startswith("1.") and "10 min timer [timer]" in listed and "call the bank" in listed
    assert reg.get("reminders").func(ctx, action="cancel", number=9) == "There is no reminder number 9."
    assert reg.get("reminders").func(ctx, action="cancel", number=1).startswith("Cancelled: ")
    assert len(reg.get("reminders").func(ctx).splitlines()) == 2


def test_messages_name_the_user_and_say_when_late():
    assert R.message({"text": "call the bank", "at": 0}, "Ivo") == "Ivo, a reminder: call the bank."
    assert R.message({"text": "10 min timer", "timer": True, "at": 0}) == "Your 10 min timer is up."
    at = dt.datetime(2026, 12, 17, 9, 5).timestamp()
    assert "(It was due at 09:05, while I was off.)" in R.message({"text": "pills", "at": at, "late": 3600})


def test_clock_gives_due_reminders(tmp_path: Path):
    box = R.Reminders(tmp_path / "r.json")
    box.add(dt.datetime.now() - dt.timedelta(seconds=1), "now")
    got = []
    clock = R.Clock(box, got.append, every=0.05).start()
    deadline = time.time() + 3
    while not got and time.time() < deadline:
        time.sleep(0.02)
    clock.stop()
    assert [r["text"] for r in got] == ["now"]
