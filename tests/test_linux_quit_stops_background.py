"""Quitting Harbor on Linux ends its background work: the cycles that prepare the Brief with no window open
stop inside the service, and a service that won't stop is ended."""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from service import brief_pace, hostplatform
from service.assistant import scheduler
from service.assistant.hub import hub
from service.proactive import cycle
from tests.test_startup_privacy_prompt import _quiet_start

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))

from harbor_shell import launcher  # noqa: E402


@pytest.mark.parametrize("plan", ["light", "as_is"])
def test_the_cycles_run_with_no_window_and_stop_when_the_service_does(monkeypatch, plan):
    run = scheduler.run                                     # the real loop; _quiet_start puts a still one there
    main = _quiet_start(monkeypatch, bundled=False)
    from service.assistant import attention_runner, day_plan_email, mail_gists
    from service.linux import executors
    from service.mail_memory import runner
    from service import attachment_index, text_me
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(hostplatform, "IS_MACOS", False)
    monkeypatch.setattr(type(hub), "has_subscribers", property(lambda self: False))
    monkeypatch.setattr(hostplatform, "engine_settings", lambda *a, **k: None)
    monkeypatch.setattr(executors, "_closing", False)
    monkeypatch.setattr(scheduler, "run", run)
    monkeypatch.setattr(scheduler, "TICK_S", 0.01)
    for module in (attention_runner, day_plan_email, mail_gists, runner, attachment_index):
        monkeypatch.setattr(module, "schedule_tick", lambda: None)
    for name in ("_start_behavior_tick", "_start_daily_brief", "_start_day_one_recompose", "_start_scheduled_sends"):
        monkeypatch.setattr(scheduler, name, lambda: None)
    monkeypatch.setattr(scheduler, "due_reminders", lambda _store: [])
    monkeypatch.setattr(text_me, "recover", lambda: None)
    monkeypatch.setattr(text_me, "start_flush", lambda: None)

    async def quiet(*_a, **_k):
        return None
    monkeypatch.setattr(scheduler, "_poll_codex", quiet)
    monkeypatch.setattr(scheduler, "_checkin_tick", quiet)

    monkeypatch.setattr(brief_pace, "automatic_plan", lambda now, state: plan)
    monkeypatch.setattr(brief_pace, "may_start", lambda kind: True)
    monkeypatch.setattr(brief_pace, "build_gap_passed", lambda last: True)
    monkeypatch.setattr(cycle, "_remote_background_paused", lambda: False)
    monkeypatch.setattr(cycle, "_foreground", lambda: False)
    monkeypatch.setattr(cycle, "_model_brief_stale", lambda state: False)
    monkeypatch.setattr(cycle, "idle_refresh_due", lambda *a, **k: False)
    monkeypatch.setattr(cycle.handled, "due", lambda: False)
    from service.proactive import brief_warmup, return_refresh
    monkeypatch.setattr(brief_warmup, "building", lambda: False)
    monkeypatch.setattr(return_refresh, "due", lambda: False)
    for name, value in (("_task", None), ("_rerun", None), ("_next_tick_at", 0.0), ("IDLE_GAP_S", 0.0),
                        ("ACTING_GAP_S", 0.0)):
        monkeypatch.setattr(cycle, name, value)
    began, cut = [], []

    async def work(**_kw):
        began.append(time.monotonic())
        if len(began) < 3:
            return {"status": "done"}
        try:
            await asyncio.sleep(60)                         # a model call under way when Harbor quits
        except asyncio.CancelledError:
            cut.append(True)
            raise
    monkeypatch.setattr(cycle, "run_cycle", work)

    async def go():
        async with main.lifespan(None):
            for _ in range(1000):
                if len(began) == 3:
                    break
                await asyncio.sleep(0.01)
            assert len(began) == 3 and cycle.running()
        assert cut == [True] and not cycle.running()
        await asyncio.sleep(0.2)                            # twenty of the scheduler's ticks
        assert len(began) == 3
        left = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        assert not left, left
    asyncio.run(asyncio.wait_for(go(), 60))


def test_a_service_that_will_not_stop_is_ended(monkeypatch, tmp_path):
    ready = tmp_path / "ready"
    code = ("import pathlib, signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "pathlib.Path(sys.argv[1]).touch(); time.sleep(120)")
    child = subprocess.Popen([sys.executable, "-c", code, str(ready)])
    try:
        end = time.monotonic() + 30
        while not ready.exists() and time.monotonic() < end and child.poll() is None:
            time.sleep(0.02)
        assert ready.exists()
        monkeypatch.setattr(launcher, "STOP_TIMEOUT", 0.3)
        harbor = launcher.Launcher(None)
        harbor.service = child
        harbor.stop()
        assert child.returncode == -9
        with pytest.raises(ProcessLookupError):
            os.kill(child.pid, 0)
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
