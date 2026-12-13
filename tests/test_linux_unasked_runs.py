"""The evening check-in and the Daily Summary on Linux, where the service reads its own sources: they run
with no card open, and a card that opens later is told once (service/assistant/scheduler.py)."""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from service import hostplatform, idle, quiet_hold
from service.assistant import brief, checkin, scheduler
from service.assistant.hub import hub
from service.assistant.store import AssistantStore

ZONE = "America/Los_Angeles"
DAY = "2026-10-17"
READY = {"FULL": "Your day.", "TODAY": "Today: nothing.", "MESSAGES": "", "READY": "1"}
EVENING = datetime(2026, 10, 17, 17, 30, tzinfo=ZoneInfo(ZONE)).timestamp()


@pytest.fixture
def store(monkeypatch, tmp_path):
    made = AssistantStore(tmp_path / "assistant.db")
    for module in (scheduler, brief):
        monkeypatch.setattr(module, "assistant_store", made)
    monkeypatch.setattr(hub, "_store", made)
    monkeypatch.setattr(hub, "_subs", set())
    monkeypatch.setattr(checkin, "STATE_PATH", tmp_path / "checkins.json")
    monkeypatch.setattr(scheduler, "_brief_state_path", lambda: tmp_path / "brief_state.json")
    for name, value in (("_last_brief", None), ("_last_brief_loaded", False), ("_brief_attempts", {}), ("_brief_task", None),
                        ("_YIELD_POLL_S", 0.01)):
        monkeypatch.setattr(scheduler, name, value)
    monkeypatch.setattr(scheduler, "_held_for_chat", lambda: False)
    # The new store is a first launch; its permission grace has tests of its own, and reads
    # sync states other tests leave behind (test_linux_calendar's calendar, for one).
    monkeypatch.setattr(scheduler, "_awaiting_first_permission", lambda _now: False)
    _power(monkeypatch, on_ac=True)
    monkeypatch.setattr(idle, "_foreground_turns", 0)
    monkeypatch.setattr("service.attention.detectors.local_timezone", lambda: ZONE)
    monkeypatch.setattr(quiet_hold, "_quiet_now", lambda: False)
    monkeypatch.setattr(brief, "_sections", AsyncMock(return_value=READY))
    monkeypatch.setattr(scheduler, "_pending_slot",
                        lambda now: None if scheduler._slot_delivered(date(2026, 10, 17), "evening") else (date(2026, 10, 17), "evening"))
    made.today_save_task({"title": "Write intro", "day": DAY, "duration_minutes": 30, "priority": 2})
    return made


@pytest.fixture(params=["linux", "mac"])
def linux(request, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", request.param == "linux")
    return request.param == "linux"


def _power(monkeypatch, *, on_ac=True, saver=False, fails=False):
    """What the computer says about its power (service/linux/signals.power)."""
    from service.linux import signals

    def power():
        if fails:
            raise OSError("no power supply information")
        return on_ac, (None if on_ac else 64), saver
    monkeypatch.setattr(signals, "power", power)


def _open_a_card(store, times=1):
    """What a card that connects now is sent, acknowledging each event as the card does."""
    async def go():
        got = []
        for _ in range(times):
            async for event in hub.events(rotate_after=0.05):
                if event["type"] != "heartbeat":
                    got.append(event)
                    store.acknowledge_event(event["event_id"], event["type"])
        return got
    return asyncio.run(go())


def _clock(monkeypatch, day):
    class Clock(datetime):
        @classmethod
        def fromtimestamp(cls, stamp, tz=None):
            found = datetime.fromtimestamp(stamp, tz)
            # "Now" is the day under test, whatever day the tests run on.
            return datetime(day.year, day.month, day.day, 18) if abs(stamp - datetime.now().timestamp()) < 60 else found
    monkeypatch.setattr(quiet_hold, "datetime", Clock)


def _check_in():
    asyncio.run(scheduler._checkin_tick(EVENING))


def _summary(start=scheduler._start_daily_brief):
    async def go():
        task = start()
        if task is not None:
            await task
        return task is not None
    return asyncio.run(go())


def _rebuild(monkeypatch):
    """The first day's rebuild, due now."""
    monkeypatch.setattr(scheduler, "_pending_recompose", lambda now: (date(2026, 10, 17), "evening", "rebuilt"))
    return _summary(scheduler._start_day_one_recompose)


def _saved(store, kind):
    return [row for row in store.pending_events() if row["payload"]["type"] == kind]


def test_the_check_in_waits_for_a_card_only_on_a_mac(store, linux, monkeypatch):
    _check_in()
    _check_in()
    assert len(_saved(store, "checkin")) == (1 if linux else 0)
    # Nothing was asked on the Mac, so the evening isn't used up.
    assert (checkin.day_record(DAY).get("notified_at") is not None) is linux
    if linux:
        _clock(monkeypatch, date(2026, 10, 17))
        assert [e["type"] for e in _open_a_card(store, times=2)] == ["checkin"]


def test_the_summary_waits_for_a_card_only_on_a_mac(store, linux, monkeypatch):
    assert _summary() is linux
    assert not _summary()
    assert len(_saved(store, "daily_brief")) == (1 if linux else 0)
    if linux:
        _clock(monkeypatch, date.today())
        assert [e["text"] for e in _open_a_card(store, times=2)] == ["Your day."]


def test_the_first_days_rebuild_waits_for_a_card_only_on_a_mac(store, linux, monkeypatch):
    monkeypatch.setattr(scheduler, "_pending_recompose", lambda now: (date(2026, 10, 17), "evening", "rebuilt"))
    assert _summary(scheduler._start_day_one_recompose) is linux


def test_on_a_mac_a_connected_app_is_the_whole_gate(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(hub, "_subs", set())
    assert scheduler._may_run_unasked() is hub.has_subscribers is False
    monkeypatch.setattr(hub, "_subs", {object()})
    assert scheduler._may_run_unasked() is hub.has_subscribers is True


def test_a_turn_still_holds_everything_back(store, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(idle, "foreground_busy", lambda: True)
    _check_in()
    assert not _summary() and store.pending_events() == [] and checkin.day_record(DAY).get("notified_at") is None


def test_a_save_that_fails_leaves_the_check_in_due(store, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    with monkeypatch.context() as broken:
        broken.setattr(store, "enqueue_event", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(OSError):
            _check_in()
    assert checkin.day_record(DAY).get("notified_at") is None
    _check_in()
    assert len(_saved(store, "checkin")) == 1


def test_evenings_nobody_saw_do_not_pile_up(store, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    _check_in()
    _clock(monkeypatch, date(2026, 10, 17) + timedelta(days=3))
    assert _open_a_card(store) == [] and store.pending_events() == []


@pytest.mark.parametrize("on_ac, saver", [(False, False), (True, True)], ids=["battery", "power-saver"])
def test_with_no_window_the_summary_waits_while_saving_power(store, monkeypatch, on_ac, saver):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    _power(monkeypatch, on_ac=on_ac, saver=saver)
    assert not _summary() and not _rebuild(monkeypatch)
    assert store.pending_events() == [] and scheduler._brief_attempts == {}      # not an attempt: still due
    _check_in()
    assert len(_saved(store, "checkin")) == 1                                   # it only stores a card
    _power(monkeypatch, on_ac=True)
    assert _summary() and len(_saved(store, "daily_brief")) == 1


def test_with_a_window_open_the_summary_runs_on_battery(store, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    _power(monkeypatch, on_ac=False, saver=True)
    monkeypatch.setattr(hub, "_subs", {object()})
    assert _summary()


def test_power_that_cannot_be_read_counts_as_plugged_in(store, monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    _power(monkeypatch, fails=True)
    assert _summary()


def test_a_mac_never_reads_the_power_for_the_summary(store, monkeypatch):
    from service.linux import signals
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(hub, "_subs", {object()})
    monkeypatch.setattr(signals, "power", lambda: (_ for _ in ()).throw(AssertionError("asked on a Mac")))
    assert _summary()
