"""service/linux/wl_helper.py with a stand-in for the helper: a small script that writes the
lines the real one does. The real helper is checked under sway by tests/linux/shell."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import textwrap
import time

os.environ.setdefault("HARBOR_HOME", tempfile.mkdtemp(prefix="harbor-wl-helper-"))

import pytest

from service import build_features
from service.linux import capabilities, signals, wl_helper

READY = '{"event":"ready","idle":true,"windows":true,"inhibit":true}'


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(wl_helper, "RETRY_S", (0.01, 0.01))
    monkeypatch.setattr(wl_helper, "STOP_S", 1.0)
    yield
    signals.set_idle_source(None)


def helper(tmp_path, body: str):
    """A program that counts its starts in `starts`, then runs `body`."""
    path = tmp_path / "helper"
    path.write_text(f"#!{sys.executable}\n" + textwrap.dedent("""\
        import os, sys, time
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "starts"), "a") as f:
            f.write(" ".join(sys.argv[1:]) + " | " + " ".join(sorted(os.environ)) + "\\n")
        def say(line): print(line, flush=True)
        """) + textwrap.dedent(body))
    path.chmod(0o755)
    return path


def starts(tmp_path) -> list[str]:
    return (tmp_path / "starts").read_text().splitlines()


async def until(check, seconds=10.0):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, "it never happened"
        await asyncio.sleep(0.01)


# -- what the lines mean ----------------------------------------------------------------

def test_idle_time_counts_from_the_helpers_word(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(wl_helper.time, "monotonic", lambda: now[0])
    idle = wl_helper.Idle()
    assert idle.seconds() is None                       # not started: unknown, never 0
    idle.hear(b'{"event":"idle","after":60}')
    assert idle.seconds() is None                       # nothing counts before "ready"
    assert idle.hear(READY.encode()) is True and idle.seconds() == 0.0
    idle.hear(b'{"event":"idle","after":60}')
    now[0] += 240
    assert idle.seconds() == 300.0
    idle.hear(b'{"event":"active"}')
    assert idle.seconds() == 0.0
    idle.forget()
    assert idle.seconds() is None


def test_a_desktop_that_offers_no_idle_time_is_unknown():
    idle = wl_helper.Idle()
    assert idle.hear(READY.replace('"idle":true', '"idle":false').encode()) is False
    assert idle.seconds() is None


@pytest.mark.parametrize("line", [b"", b"nonsense\n", b"[1]\n", b"null\n", b'{"event":7}\n', b"\xff\xfe\n",
                                  b'{"event":"front","app_id":"org.example.Invented"}\n'])
def test_any_other_line_changes_nothing(line):
    idle = wl_helper.Idle()
    idle.hear(READY.encode())
    assert idle.hear(line) is None and idle.seconds() == 0.0


# -- running it -------------------------------------------------------------------------

def test_the_answer_reaches_signals_and_the_helper_ends_with_harbor(tmp_path, monkeypatch):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-invented")
    monkeypatch.setenv("INVENTED_SECRET", "x")
    path = helper(tmp_path, f"""
        say('{READY}')
        say('{{"event":"idle","after":60}}')
        sys.stdin.read()
        open(os.path.join(here, "ended"), "w").close()
        """)

    async def scenario():
        task = asyncio.create_task(wl_helper.run(path))
        await until(lambda: signals._idle_source and (signals._idle_source() or 0) >= 60)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await until((tmp_path / "ended").exists)
    asyncio.run(scenario())
    assert signals._idle_source is None
    [started] = starts(tmp_path)
    assert started.startswith("--idle 60 --no-windows |")       # never asks for the front window
    assert "WAYLAND_DISPLAY" in started and "INVENTED_SECRET" not in started


def test_a_helper_that_ignores_its_stdin_is_still_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(wl_helper, "STOP_S", 0.1)
    path = helper(tmp_path, f"""
        open(os.path.join(here, "pid"), "w").write(str(os.getpid()))
        say('{READY}')
        time.sleep(60)
        """)

    async def scenario():
        task = asyncio.create_task(wl_helper.run(path))
        await until(lambda: signals._idle_source and signals._idle_source() == 0.0)
        task.cancel()
        await asyncio.wait({task}, timeout=5)
        assert task.done()

        def gone():
            try:
                os.kill(int((tmp_path / "pid").read_text()), 0)
            except ProcessLookupError:
                return True
            return False
        await until(gone)
    asyncio.run(scenario())


@pytest.mark.parametrize("body, times", [
    ("sys.exit(3)", 1),                                                     # no Wayland display
    (f"say('{READY}'.replace('true', 'false'))", 1),                        # GNOME
    (f"say('{READY}')", 3),                                                 # ended: tried again, then not
    ("print('x' * 100000, flush=True); sys.stdin.read()", 3),
])
def test_when_it_is_started_again(tmp_path, body, times):
    path = helper(tmp_path, body)
    asyncio.run(asyncio.wait_for(wl_helper.run(path), 30))
    assert len(starts(tmp_path)) == times
    assert signals._idle_source is None                                     # logind is asked instead


def test_a_program_that_cannot_run_stops_nothing(tmp_path):
    asyncio.run(asyncio.wait_for(wl_helper.run(tmp_path / "missing"), 10))
    assert signals._idle_source is None


# -- when it is used at all ---------------------------------------------------------------

@pytest.mark.parametrize("display, installed, used", [("wayland-0", True, True), ("", True, False),
                                                      ("wayland-0", False, False)])
def test_it_is_started_only_on_wayland_and_where_it_is_installed(tmp_path, monkeypatch, display, installed, used):
    begun = []
    monkeypatch.setenv("WAYLAND_DISPLAY", display)
    monkeypatch.setattr(wl_helper, "program", lambda: tmp_path if installed else None)
    monkeypatch.setattr(capabilities, "background", lambda work, name: (work.close(), begun.append(name)))
    wl_helper.start()
    assert begun == (["linux-wayland-helper"] if used else [])


def test_only_a_built_harbor_has_one(tmp_path, monkeypatch):
    service = tmp_path / "lib" / "harbor" / "backend" / "service" / "linux"
    service.mkdir(parents=True)
    monkeypatch.setattr(wl_helper, "__file__", str(service / "wl_helper.py"))
    found = tmp_path / "lib" / "harbor" / "harbor-wl-helper"
    found.write_text("")
    monkeypatch.setattr(build_features, "packaged", lambda: True)
    assert wl_helper.program() is None                                      # not a program
    found.chmod(0o755)
    assert wl_helper.program() == found.resolve()
    monkeypatch.setattr(build_features, "packaged", lambda: False)
    assert wl_helper.program() is None                                      # a source checkout
