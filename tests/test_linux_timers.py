"""Timers and alarms on Linux: the Mac's schedule, rung as desktop notifications."""
from __future__ import annotations

import asyncio
import contextlib
import sys
import time
from types import SimpleNamespace

import pytest

import service.linux
from service import hostplatform
from service.linux.features import timers as feature
from service.tools import timers_alarms as T
from service.tools.registry import REGISTRY


class Desktop:
    def __init__(self):
        self.shown, self.refuse = [], 0

    async def send(self, title, body, **more):
        if self.refuse:
            self.refuse -= 1
            return False
        self.shown.append(SimpleNamespace(title=title, body=body, **more))
        return True


@pytest.fixture(autouse=True)
def desktop(monkeypatch, tmp_path):
    fake = Desktop()
    monkeypatch.setitem(sys.modules, "service.linux.notify", fake)
    monkeypatch.setattr(service.linux, "notify", fake, raising=False)
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(feature, "_RETRY_S", 0.01)
    monkeypatch.setattr(T, "_STORE", tmp_path / "timers.json")
    monkeypatch.setattr(T, "_TIMERS", {})
    monkeypatch.setattr(T, "_TASKS", {})

    def never(*_args, **_more):
        raise AssertionError("a Mac program was started")
    monkeypatch.setattr(T.subprocess, "run", never)
    yield fake
    for task in T._TASKS.values():
        task.cancel()


async def until(check):
    for _ in range(200):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it never happened")


def saved(kind, late, **more):
    T._TIMERS["t1"] = {"kind": kind, "label": "", "deadline": time.time() - late,
                       "created": time.time() - late - 60, **more}


async def test_a_timer_rings_and_can_be_given_ten_more_minutes(desktop):
    await REGISTRY["set_timer"].func(duration="0.05 seconds", label="pasta")
    await until(lambda: desktop.shown)
    note, = desktop.shown
    assert (note.title, note.body, note.urgency, note.sound) == ("pasta", "Time's up", "critical", "alarm")
    assert T._TIMERS == {}
    note.on_action("snooze")
    await until(lambda: T._TIMERS)
    again, = T._TIMERS.values()
    assert again["label"] == "pasta" and 595 < again["deadline"] - time.time() <= 600


async def test_stop_sets_nothing_again(desktop):
    saved("timer", 1)
    T.rearm_all()
    await until(lambda: desktop.shown)
    desktop.shown[0].on_action("stop")
    await asyncio.sleep(0.05)
    assert T._TIMERS == {}


async def test_a_refused_notification_is_tried_again(desktop):
    desktop.refuse = 2
    saved("alarm", 1)
    T.rearm_all()
    await until(lambda: desktop.shown)
    assert [note.body for note in desktop.shown] == ["Alarm"]


async def test_what_was_slept_through_is_named_without_a_sound(desktop):
    saved("alarm", 3 * 3600)
    T.rearm_all()
    await until(lambda: desktop.shown)
    note, = desktop.shown
    assert note.title.startswith("Missed") and note.body.startswith("Alarm (") and note.sound == ""
    assert T._TIMERS == {}


async def test_the_same_when_the_computer_wakes_with_harbor_running(desktop):
    saved("timer", 3 * 3600)
    T._arm("t1")
    await until(lambda: desktop.shown)
    assert desktop.shown[0].title.startswith("Missed")


async def test_a_daily_alarm_slept_through_is_back_for_its_next_time(desktop):
    saved("alarm", 3 * 3600, repeat=True)
    T.rearm_all()
    await until(lambda: desktop.shown)
    assert T._TIMERS["t1"]["deadline"] > time.time()


async def test_days_later_nothing_is_said(desktop):
    saved("timer", 3 * 86400)
    T.rearm_all()
    await asyncio.sleep(0.05)
    assert desktop.shown == [] and T._TIMERS == {}


async def test_waking_looks_at_every_deadline_at_once(desktop, monkeypatch):
    T._TIMERS["t1"] = {"kind": "timer", "label": "tea", "deadline": time.time() + 20, "created": time.time()}
    T._arm("t1")
    await asyncio.sleep(0.02)
    T._TIMERS["t1"]["deadline"] = time.time() - 1       # 20 s passed while it slept
    T.resume()
    await until(lambda: desktop.shown)
    assert desktop.shown[0].title == "tea"


class Player:
    """A session bus with two media players."""
    BusError = type("BusError", (Exception,), {})

    def __init__(self):
        self.states = {"org.mpris.MediaPlayer2.radio": "Playing", "org.mpris.MediaPlayer2.film": "Paused",
                       "org.mpris.MediaPlayer2.stuck": None, "org.example.Other": "Playing"}

    @contextlib.contextmanager
    def connect(self, _which):
        yield self

    def names(self):
        return list(self.states)

    def get(self, name, _path, _interface, _prop):
        if self.states[name] is None:
            raise self.BusError("no answer")
        return self.states[name]

    def call(self, name, _path, _interface, method):
        assert method == "Pause"
        self.states[name] = "Paused"


async def test_the_sleep_timer_pauses_only_what_is_playing(desktop, monkeypatch):
    bus = Player()
    monkeypatch.setitem(sys.modules, "service.linux.bus", bus)
    monkeypatch.setattr(service.linux, "bus", bus, raising=False)
    saved("sleep", 1, label="Sleep timer")
    T.rearm_all()
    await until(lambda: desktop.shown)
    assert desktop.shown[0].body == "Playback paused" and desktop.shown[0].sound == ""
    assert bus.states["org.mpris.MediaPlayer2.radio"] == "Paused"
    assert bus.states["org.example.Other"] == "Playing"
    saved("sleep", 1, label="Sleep timer")
    T.rearm_all()
    await until(lambda: len(desktop.shown) == 2)
    assert "nothing playing" in desktop.shown[1].body


def test_both_tools_are_offered():
    assert feature.tools() == {"set_timer": "", "manage_timers": ""}
