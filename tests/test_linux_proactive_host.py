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


@pytest.fixture
def linux(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(type(hub), "has_subscribers", property(lambda self: False))


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(type(hub), "has_subscribers", property(lambda self: False))


def _executors(monkeypatch, *kinds):
    module = types.SimpleNamespace(available=lambda kind=None: kind in kinds,
                                   NOTHING_SET_UP="Nothing on this computer is set up for Harbor to do that.")
    package = types.ModuleType("service.linux")
    package.executors = module
    monkeypatch.setitem(sys.modules, "service.linux", package)
    monkeypatch.setitem(sys.modules, "service.linux.executors", module)


def _signals(monkeypatch, **functions):
    module = types.SimpleNamespace(**functions)
    package = types.ModuleType("service.linux")
    package.signals = module
    monkeypatch.setitem(sys.modules, "service.linux", package)
    monkeypatch.setitem(sys.modules, "service.linux.signals", module)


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
    _executors(monkeypatch, "create_reminder")
    assert host.can_write("create_reminder")
    assert not host.can_write("create_calendar_event")
    plan = {"fingerprint": "f1", "title": "Dentist", "day": "2026-12-14", "timezone": "UTC",
            "start_ts": time.time() + 86400, "duration_min": 30}
    result = asyncio.run(autoadd.create_event(plan))
    assert result == {"ok": False, "status": "blocked", "error": "Nothing on this computer is set up for Harbor to do that."}


def test_a_platform_layer_that_fails_writes_nothing(linux, monkeypatch):
    def broken(kind=None):
        raise RuntimeError("no bus")
    _executors(monkeypatch)
    sys.modules["service.linux.executors"].available = broken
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


# --- which mailboxes the Brief says it couldn't check ---------------------------------------

NOW = 1_790_000_000.0


@pytest.fixture
def mailboxes(monkeypatch, tmp_path):
    """Harbor's own (not Google) mailboxes: one read just now, one whose password was refused. No Google
    account was ever linked, so there is no gmail.json."""
    from service import gmail_source
    from service.tools import email_tools
    held = {"ada@mail.example": {"auth_expired": False, "provider": "imap"},
            "club@mail.example": {"auth_expired": True, "provider": "imap"}}
    reader = types.ModuleType("service.providers.mail.reader")
    reader.connected = lambda: {a: dict(item) for a, item in held.items()}
    package = types.ModuleType("service.providers.mail")
    package.reader = reader
    monkeypatch.setitem(sys.modules, "service.providers.mail", package)
    monkeypatch.setitem(sys.modules, "service.providers.mail.reader", reader)
    monkeypatch.setattr(gmail_source, "CONFIG_PATH", tmp_path / "gmail.json")
    monkeypatch.setattr(gmail_source, "_errors", {})
    monkeypatch.setattr(email_tools, "_external_accounts", {
        "ada@mail.example": dict(headers_verified=True, headers_at=NOW - 30),
        "club@mail.example": dict(headers_verified=True, headers_at=NOW - 30)})
    monkeypatch.setattr(email_tools, "_source_receipt", lambda value: float(value or 0))
    monkeypatch.setattr(email_tools, "_email_available", False)
    return held


def test_a_mailbox_that_needs_signing_in_is_named(linux, mailboxes):
    status = cycle.google_mail_status(NOW)
    assert status == (["ada@mail.example"], ["club@mail.example"], {"club@mail.example": "reconnect"})
    view = cycle.honest({}, [dict(source="email", ready=True)], *status)
    assert view["unread"] == ["email"] and view["mail_unread_by"] == ["club@mail.example"]
    mailboxes["club@mail.example"]["auth_expired"] = False
    assert cycle.google_mail_status(NOW) == (["ada@mail.example", "club@mail.example"], [], {})


def test_google_and_other_mailboxes_are_judged_together(linux, mailboxes):
    import json
    from service import gmail_source
    from service.tools import email_tools
    gmail_source.CONFIG_PATH.write_text(json.dumps({"accounts": {"ada@gmail.com": {
        "refresh_token": "test", "client_id": "test", "scopes": [gmail_source.SCOPE]}}}))
    email_tools._external_accounts["ada@gmail.com"] = dict(headers_verified=True, headers_at=NOW - 3600)
    assert cycle.google_mail_status(NOW) == (["ada@mail.example"], ["ada@gmail.com", "club@mail.example"],
                                             {"ada@gmail.com": "syncing", "club@mail.example": "reconnect"})


def test_a_locked_account_is_named_with_what_to_do(linux, mailboxes):
    from service.providers.mail import reader
    said = "Unlock your keyring, then try again."
    # One Harbor already lists, and a Google account it can't list while the keyring is locked.
    reader.locked = lambda: {"ada@mail.example": said, "ada@gmail.com": said}
    status = cycle.google_mail_status(NOW)
    assert status == ([], ["ada@gmail.com", "ada@mail.example", "club@mail.example"],
                      {"ada@gmail.com": "locked", "ada@mail.example": "locked", "club@mail.example": "reconnect"})
    view = cycle.honest({}, [dict(source="email", ready=True)], *status)
    assert view["unread"] == ["email"] and view["mail_locked"] == {"ada@gmail.com": said, "ada@mail.example": said}


def test_on_a_mac_only_google_accounts_are_asked_about(mac, mailboxes):
    sys.modules["service.providers.mail.reader"].locked = lambda: {"ada@gmail.com": "locked"}
    assert cycle.google_mail_status(NOW) == ([], [], {})
