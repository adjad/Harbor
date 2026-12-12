"""harbor-wl-helper against a private headless sway (see .github/workflows/linux-shell.yml for how CI
starts sway). Named check_* like the rest of this folder. Skipped with a reason when gcc, wayland-scanner,
sway or GTK are missing, unless HARBOR_LIVE=1, when a missing tool is a failure."""
from __future__ import annotations

import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

HELPER_DIR = Path(__file__).resolve().parents[3] / "linux" / "wl-helper"
LIVE = os.environ.get("HARBOR_LIVE") == "1"
TITLE = "private-title-9f3a1c"

GTK_APP = f"""
import sys, gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk
GLib.set_prgname(sys.argv[1])
app = Gtk.Application(application_id=sys.argv[1], flags=Gio.ApplicationFlags.NON_UNIQUE)
def go(a):
    Gtk.ApplicationWindow(application=a, title={TITLE!r}, default_width=240, default_height=120,
                          child=Gtk.Label(label="x")).present()
app.connect("activate", go)
app.run([])
"""


def need(ok: bool, reason: str) -> None:
    if ok:
        return
    if LIVE:
        pytest.fail(f"HARBOR_LIVE=1 and {reason}")
    pytest.skip(reason)


class Helper:
    def __init__(self, binary: Path, env: dict[str, str], *args: str):
        self.proc = subprocess.Popen([str(binary), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, env=env, text=True, encoding="utf-8", errors="replace")
        self.lines: queue.Queue[str] = queue.Queue()
        self.seen: list[dict] = []
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        for line in self.proc.stdout:  # type: ignore[union-attr]
            self.lines.put(line)

    def wait_for(self, pred, timeout: float = 8.0) -> dict:
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise AssertionError(f"timed out; saw {self.seen}")
            try:
                line = self.lines.get(timeout=left)
            except queue.Empty:
                continue
            event = json.loads(line)
            self.seen.append(event)
            if pred(event):
                return event

    def send(self, text: str) -> None:
        self.proc.stdin.write(text + "\n")  # type: ignore[union-attr]
        self.proc.stdin.flush()  # type: ignore[union-attr]

    def finish(self, timeout: float = 5.0) -> int:
        try:
            self.proc.stdin.close()  # type: ignore[union-attr]
        except OSError:
            pass
        try:
            return self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            raise

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()


@pytest.fixture(scope="session")
def helper_binary(tmp_path_factory) -> Path:
    need(shutil.which("gcc") is not None, "gcc is missing")
    need(shutil.which("wayland-scanner") is not None, "wayland-scanner is missing (libwayland-bin)")
    need(shutil.which("make") is not None, "make is missing")
    out = tmp_path_factory.mktemp("wl-helper-build")
    done = subprocess.run(["make", "-C", str(HELPER_DIR), f"OUT={out}"], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    return out / "harbor-wl-helper"


@pytest.fixture(scope="session")
def sway():
    need(shutil.which("sway") is not None, "sway is missing")
    runtime = tempfile.mkdtemp(prefix="hwl-", dir="/tmp")  # short: socket paths are limited to 108 bytes
    os.chmod(runtime, 0o700)
    conf = Path(runtime) / "sway.conf"
    conf.write_text("output HEADLESS-1 resolution 1280x720\nfloating_modifier none\n")
    env = {**os.environ, "XDG_RUNTIME_DIR": runtime, "WLR_BACKENDS": "headless", "WLR_LIBINPUT_NO_DEVICES": "1",
           "WLR_RENDERER": "pixman", "GDK_BACKEND": "wayland"}
    env.pop("WAYLAND_DISPLAY", None)
    env.pop("DISPLAY", None)
    log = open(Path(runtime) / "sway.log", "w")
    proc = subprocess.Popen(["sway", "-c", str(conf)], env=env, stdout=log, stderr=log, start_new_session=True)
    socket_name = None
    for _ in range(100):
        found = sorted(p.name for p in Path(runtime).glob("wayland-*") if not p.name.endswith(".lock"))
        if found:
            socket_name = found[0]
            break
        if proc.poll() is not None:
            break
        time.sleep(0.1)
    if socket_name is None:
        proc.kill()
        pytest.fail("sway did not start: " + (Path(runtime) / "sway.log").read_text())
    env["WAYLAND_DISPLAY"] = socket_name
    yield env
    os.killpg(proc.pid, signal.SIGTERM)
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
    shutil.rmtree(runtime, ignore_errors=True)


@pytest.fixture
def helper(helper_binary, sway):
    made: list[Helper] = []

    def start(*args: str) -> Helper:
        h = Helper(helper_binary, sway, *args)
        made.append(h)
        return h

    yield start
    for h in made:
        h.stop()


def test_escaping_unit_test_passes(tmp_path):
    need(shutil.which("gcc") is not None, "gcc is missing")
    done = subprocess.run(["make", "-C", str(HELPER_DIR), f"OUT={tmp_path}", "check"], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "jsonesc: ok" in done.stdout


def test_ready_lists_the_protocols_sway_offers(helper):
    h = helper("--idle", "30")
    ready = h.wait_for(lambda e: e["event"] == "ready")
    assert ready == {"event": "ready", "idle": True, "windows": True, "inhibit": True}
    assert h.finish() == 0


def test_no_windows_flag_turns_windows_off(helper):
    h = helper("--no-windows")
    assert h.wait_for(lambda e: e["event"] == "ready")["windows"] is False
    assert h.finish() == 0


def test_idle_event_arrives_after_the_timeout(helper):
    h = helper("--idle", "1")
    h.wait_for(lambda e: e["event"] == "ready")
    started = time.monotonic()
    idle = h.wait_for(lambda e: e["event"] == "idle")
    assert idle == {"event": "idle", "after": 1}
    assert time.monotonic() - started < 6
    assert h.finish() == 0


def test_front_follows_focus_and_never_leaks_the_title(helper, sway):
    gi_ok = subprocess.run(["/usr/bin/python3", "-c", "import gi; gi.require_version('Gtk','4.0')"],
                           capture_output=True).returncode == 0
    need(gi_ok, "python3-gi with GTK 4 is missing")
    h = helper("--idle", "600")
    h.wait_for(lambda e: e["event"] == "ready")
    h.wait_for(lambda e: e == {"event": "front", "app_id": ""})
    apps: list[subprocess.Popen] = []

    def open_app(app_id: str) -> subprocess.Popen:
        p = subprocess.Popen(["/usr/bin/python3", "-c", GTK_APP, app_id], env=sway,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        apps.append(p)
        return p

    def front(app_id: str):
        return lambda e: e == {"event": "front", "app_id": app_id}

    try:
        open_app("com.example.one")
        h.wait_for(front("com.example.one"), timeout=20)
        two = open_app("com.example.two")
        h.wait_for(front("com.example.two"), timeout=20)
        two.terminate()
        h.wait_for(front("com.example.one"), timeout=20)
        apps[0].terminate()
        h.wait_for(front(""), timeout=20)
    finally:
        for p in apps:
            p.kill()
            p.wait()
    assert h.finish() == 0
    assert TITLE not in json.dumps(h.seen)


def test_inhibit_commands_are_accepted_and_quit_ends_it(helper):
    h = helper()
    h.wait_for(lambda e: e["event"] == "ready")
    h.send("inhibit on")
    h.send("inhibit off")
    h.send("not a command")
    h.send("x" * 5000)  # over-long lines are dropped whole
    time.sleep(0.3)
    assert h.proc.poll() is None
    h.send("quit")
    assert h.proc.wait(5) == 0


def test_stdin_eof_ends_it_with_zero(helper):
    h = helper()
    h.wait_for(lambda e: e["event"] == "ready")
    assert h.finish() == 0


def test_no_display_exits_3_with_one_line(helper_binary, tmp_path):
    run = tmp_path / "empty"
    run.mkdir(mode=0o700)
    env = {k: v for k, v in os.environ.items() if k not in ("WAYLAND_DISPLAY", "WAYLAND_SOCKET", "DISPLAY")}
    env["XDG_RUNTIME_DIR"] = str(run)
    done = subprocess.run([str(helper_binary)], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
    assert done.returncode == 3
    assert done.stdout == ""
    assert len(done.stderr.strip().splitlines()) == 1


@pytest.mark.parametrize("args", [["--idle", "0"], ["--idle", "86401"], ["--idle", "x"], ["--idle"], ["--bogus"]])
def test_bad_arguments_exit_2(helper_binary, args):
    done = subprocess.run([str(helper_binary), *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
    assert done.returncode == 2


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q", "--noconftest", "-p", "no:cacheprovider"]))
