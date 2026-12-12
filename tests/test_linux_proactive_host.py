"""The proactive cycle on Linux: nothing stalls because no window is open, and nothing is written
that this computer can't carry out (service/proactive/host.py)."""
from __future__ import annotations

import asyncio
import sys
import time
import types

import pytest

from service import brief_pace, hostplatform
from service.assistant.hub import hub
from service.proactive import autoadd, cycle, followups, host
from service.proactive.store import ProactiveStore
from tests import test_followups_cycle as fc
from tests import test_proactive_auto_add as aa
from tests.test_followups_cycle import native  # noqa: F401 (a fixture)


@pytest.fixture
def linux(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(type(hub), "has_subscribers", property(lambda self: False))


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(type(hub), "has_subscribers", property(lambda self: False))


def _executors(monkeypatch, *kinds):
    from service.linux import executors
    ran = []

    def write(event):
        executors.begin()
        ran.append(event["type"])
        return {"ok": True, "status": "succeeded", "error": "", "source_id": "S-9", "title": event["title"],
                "due_ts": event["due_ts"]}
    for name, empty in (("_handlers", {}), ("_running", {}), ("_starts", {}), ("_closing", False)):
        monkeypatch.setattr(executors, name, empty)
    for kind in kinds:
        executors.register(kind, write, calls_begin=True)
    return ran


def _signals(monkeypatch, **functions):
    from service.linux import signals
    for name, function in functions.items():
        monkeypatch.setattr(signals, name, function)        # raises if the real module has no such name


def test_background_work_needs_no_window_on_linux(linux):
    assert host.background_allowed()


def test_background_work_still_needs_the_app_on_a_mac(mac):
    assert not host.background_allowed()
    assert not host.can_write("create_reminder")
    assert host.cannot_write_reason("create_reminder") == "The Harbor app isn't connected"


def _due(monkeypatch, plan):
    """schedule_tick with everything else allowed, so only the host's gate decides."""
    ran = []

    async def tick():
        ran.append(plan)

    monkeypatch.setattr(brief_pace, "automatic_plan", lambda now, state: plan)
    monkeypatch.setattr(brief_pace, "may_start", lambda kind: True)
    monkeypatch.setattr(brief_pace, "build_gap_passed", lambda last: True)
    monkeypatch.setattr(cycle, "_remote_background_paused", lambda: False)
    monkeypatch.setattr(cycle, "_foreground", lambda: False)
    monkeypatch.setattr(cycle.handled, "due", lambda: False)
    monkeypatch.setattr(cycle, "_task", None)
    monkeypatch.setattr(cycle, "_rerun", None)
    monkeypatch.setattr(cycle, "_next_tick_at", 0.0)
    monkeypatch.setattr(cycle, "_light_tick", tick)
    monkeypatch.setattr(cycle, "_build_tick", tick)

    async def go():
        task = cycle.schedule_tick()
        if task is not None:
            await task
    asyncio.run(go())
    return ran


@pytest.mark.parametrize("plan", ["light", "build"])
def test_the_cycle_ticks_with_the_window_closed(linux, monkeypatch, plan):
    assert _due(monkeypatch, plan) == [plan]


@pytest.mark.parametrize("plan", ["light", "build"])
def test_the_cycle_stands_down_without_the_mac_app(mac, monkeypatch, plan):
    assert _due(monkeypatch, plan) == []


def test_a_write_needs_something_to_carry_it_out(linux, monkeypatch):
    from service.linux import executors
    _executors(monkeypatch, "create_reminder")
    assert host.can_write("create_reminder")
    assert not host.can_write("create_calendar_event")
    plan = {"fingerprint": "f1", "title": "Dentist", "day": "2026-12-14", "timezone": "UTC",
            "start_ts": time.time() + 86400, "duration_min": 30}
    result = asyncio.run(autoadd.create_event(plan))
    assert result == {"ok": False, "status": "blocked", "error": executors.NOTHING_SET_UP}


def test_a_platform_layer_that_fails_writes_nothing(linux, monkeypatch):
    def broken(kind=None):
        raise RuntimeError("no bus")
    from service.linux import executors
    monkeypatch.setattr(executors, "available", broken)
    assert autoadd._app_connected_now("create_reminder") is False


def test_idle_time_comes_from_the_desktop(linux, monkeypatch):
    _signals(monkeypatch, idle_seconds=lambda: 1234.5)
    assert cycle.hid_idle_seconds() == 1234.5
    assert cycle.user_away()


def _raises():
    raise OSError("no session bus")


@pytest.mark.parametrize("reading", [lambda: None, lambda: -5, lambda: float("nan"), lambda: True, _raises])
def test_an_unreadable_idle_time_counts_as_in_use(linux, monkeypatch, reading):
    _signals(monkeypatch, idle_seconds=reading)
    assert cycle.hid_idle_seconds() is None
    assert not cycle.user_away()


def test_no_signals_module_counts_as_in_use(linux, monkeypatch):
    import service.linux
    monkeypatch.delattr(service.linux, "signals", raising=False)
    monkeypatch.setitem(sys.modules, "service.linux.signals", None)
    assert host.linux_idle_seconds() is None
    assert host.linux_last_wake() == 0.0


def test_the_last_wake_comes_from_the_desktop(linux, monkeypatch):
    woke = time.time() - 60
    _signals(monkeypatch, last_wake_epoch=lambda: woke)
    monkeypatch.setitem(followups._clock, "awake_since", time.time() - 9000)
    monkeypatch.setitem(followups._clock, "offset", time.time() - time.monotonic())
    assert followups.awake_since() == pytest.approx(woke)


def test_server_sent_mail_is_current_by_age_alone(linux):
    now = time.time()
    assert followups.apple_mail_current(now, read_at=now - 60)
    assert not followups.apple_mail_current(now, read_at=now - followups.SENT_FRESH_S - 1)
    assert not followups.apple_mail_current(now, read_at=None)
    assert not followups.apple_mail_current(now, read_at=now + 60)


def test_the_mac_rule_for_sent_mail_is_unchanged(mac):
    now = time.time()
    assert not followups.apple_mail_current(now, read_at=now - 60, started=lambda: None)


def test_linux_runs_no_mac_program(linux, monkeypatch):
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail(f"ran {a}"))
    cycle.hid_idle_seconds()
    followups._kernel_waketime()
    followups.apple_mail_current(read_at=time.time())


REMINDER = {"fingerprint": "f2", "title": "Reply to Maya", "due_ts": time.time() + 86400, "timezone": "UTC"}


@pytest.fixture
def asked(monkeypatch):
    """Every request that reaches the outbox."""
    from service.assistant import outbox
    kinds = []

    async def request(kind, payload, **_kwargs):
        kinds.append(kind)
        return {"ok": True, "status": "succeeded", "source_id": "S-1", "title": payload.get("title", "")}
    monkeypatch.setattr(outbox, "request", request)
    monkeypatch.setattr(autoadd, "_reminder_problem", lambda *a: None)
    return kinds


def test_a_reminder_needs_something_to_carry_it_out(linux, monkeypatch, asked):
    from service.linux import executors
    _executors(monkeypatch, "create_calendar_event")
    result = asyncio.run(autoadd.create_reminder(dict(REMINDER)))
    assert result == {"ok": False, "status": "blocked", "error": executors.NOTHING_SET_UP} and asked == []


def test_a_reminder_goes_through_the_registered_executor(linux, monkeypatch, tmp_path):
    """The real request, with no window open."""
    from service.assistant import outbox
    from service.assistant.store import AssistantStore
    monkeypatch.setattr(outbox, "hub", type(hub)(AssistantStore(tmp_path / "assistant.db")))
    ran = _executors(monkeypatch, "create_reminder")
    monkeypatch.setattr(autoadd, "_reminder_problem", lambda *a: None)
    result = asyncio.run(autoadd.create_reminder(dict(REMINDER)))
    assert result["ok"] is True and result["source_id"] == "S-9" and ran == ["create_reminder"]


def test_a_reminder_needs_the_app_on_a_mac(mac, asked):
    result = asyncio.run(autoadd.create_reminder(dict(REMINDER)))
    assert result == {"ok": False, "status": "blocked", "error": "The Harbor app isn't connected"} and asked == []


@pytest.fixture
def adds(monkeypatch, tmp_path):
    """Several passes over one dated text, with acting on and the real writers."""
    monkeypatch.setattr(autoadd, "_contact_name", lambda handle: "Saved Contact" if handle == aa.SAVED else "")
    from service.memory import identity
    monkeypatch.setattr(identity, "user_name", lambda: "Test Owner")
    audits = []
    monkeypatch.setattr(autoadd, "_audit", lambda event, **fields: audits.append(fields["status"]))
    store = ProactiveStore(tmp_path / "proactive")

    def passes(n, line=aa.RECITAL):
        items = aa.survivors(aa.text("Maya", line))
        return [asyncio.run(autoadd.step(items, {"calendar": [], "reminders": []}, now=aa.NOW + 60 * i, tz=aa.TZ, store=store,
                                         abort=lambda: False, existing=lambda n: [], is_enabled=lambda: True,
                                         allows=lambda arrived: True)) for i in range(n)]
    return passes, store, audits


def test_the_card_to_tap_stays_while_nothing_can_write_it(linux, monkeypatch, adds, asked):
    _executors(monkeypatch)
    passes, store, audits = adds
    results = passes(12)
    assert [len(r["tap"]) for r in results] == [1] * 12 and not any(r["added"] for r in results)
    [record] = store.auto_added().values()
    assert record["status"] == "blocked" and record["attempts"] == 0
    assert audits == ["blocked"] and asked == []                  # one line, not one a pass


def test_an_add_that_was_waiting_is_made_once_something_can_write_it(linux, monkeypatch, adds):
    passes, store, audits = adds
    _executors(monkeypatch)
    passes(2)
    _executors(monkeypatch, "create_calendar_event")
    made = []

    async def create(plan):
        made.append(plan["title"])
        return {"ok": True, "status": "succeeded", "source_id": "EV-1"}
    monkeypatch.setattr(autoadd, "create_event", create)
    monkeypatch.setitem(autoadd.WRITERS, "calendar", create)
    [result] = passes(1)
    assert len(made) == 1 and len(result["added"]) == 1 and result["tap"] == []
    assert audits == ["blocked", "added"]


def test_the_mac_still_tries_the_write_while_its_app_is_away(mac, adds, asked):
    passes, _store, audits = adds
    results = passes(2)
    assert [r["tap"] for r in results] == [[], []] and audits == ["blocked", "blocked"]


def test_a_reply_reminder_is_not_tried_on_every_pass_while_nothing_can_write_it(linux, monkeypatch, tmp_path, native):
    store = ProactiveStore(tmp_path / "proactive")
    fc.acting.set_enabled(True, now=fc.NOW - 2 * fc.D)
    _executors(monkeypatch, "create_calendar_event")
    for _ in range(3):
        assert asyncio.run(fc.step(store, write=None)) == {"added": []}
    assert native.writes == [] and fc.follow_ups(store) == []
    _executors(monkeypatch, "create_reminder")
    assert len(asyncio.run(fc.step(store, write=None))["added"]) == 1 and len(native.writes) == 1


@pytest.mark.parametrize("gecos, name", [("Ada Lovelace,Room 1,,", "Ada Lovelace"), ("Ada Lovelace", "Ada Lovelace"),
                                         ("", ""), (",,,", ""), ("ada", "")])
def test_your_name_comes_from_the_login_account_on_linux(linux, monkeypatch, gecos, name):
    import pwd
    import subprocess
    from service.memory import identity
    monkeypatch.setattr(identity, "_full_name", None)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail(f"ran {a}"))
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: types.SimpleNamespace(pw_gecos=gecos, pw_name="ada"))
    assert identity.user_name() == name


def test_an_account_with_no_record_has_no_name(linux, monkeypatch):
    import pwd
    from service.memory import identity

    def missing(uid):
        raise KeyError(uid)
    monkeypatch.setattr(identity, "_full_name", None)
    monkeypatch.setattr(pwd, "getpwuid", missing)
    assert identity.user_name() == ""


def test_the_mac_still_asks_id_for_your_name(mac, monkeypatch):
    import subprocess
    from service.memory import identity
    monkeypatch.setattr(identity, "_full_name", None)
    monkeypatch.setattr(subprocess, "run", lambda args, **k: types.SimpleNamespace(stdout="Ada Lovelace\n" if args == ["id", "-F"] else ""))
    assert identity.user_name() == "Ada Lovelace"
