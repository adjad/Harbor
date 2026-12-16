"""The real xdg-desktop-portal, asked by a process closed to debuggers as the service is.

The portal finds out who is asking by opening /proc/<pid>/root, which such a process refuses.
Its backend here is a mock that answers with invented values.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import warnings
from pathlib import Path

import pytest

from tests.linux.desktop.test_screen import PNG
from tests.linux.harness import Child, need, wait_for

BACKEND, PATH = "org.freedesktop.impl.portal.desktop.harbor", "/org/freedesktop/portal/desktop"
IMPL = "org.freedesktop.impl.portal."

# Runs closed to debuggers, like the service, and prints what each way of asking got.
CLOSED = '''
import ctypes, json, os, sys
libc = ctypes.CDLL(None, use_errno=True)
assert libc.prctl(4, 0, 0, 0, 0) == 0 and libc.prctl(3, 0, 0, 0, 0) == 0
from pathlib import Path
from service.linux import bus
from service.linux.desktop import screen, settings
from service.linux.features import document
told = {}
ask = ("org.freedesktop.appearance", "color-scheme")
with bus.connect() as b:
    for name, call in {
            "version": lambda: b.get(bus.PORTAL, bus.PORTAL_PATH, "org.freedesktop.portal.Settings", "version"),
            "read": lambda: b.call(bus.PORTAL, bus.PORTAL_PATH, "org.freedesktop.portal.Settings", "Read", "ss", ask)[0],
    }.items():
        try:
            told["direct " + name] = repr(call())
        except bus.BusError as exc:
            told["direct " + name] = f"refused: {exc.name}: {exc.message}"
told["scheme"] = settings.color_scheme()
told["screenshot version"] = bus.portal_version("org.freedesktop.portal.Screenshot")
dest = Path(sys.argv[1])
told["note"] = screen._portal_take("screen", dest)
told["bytes"] = dest.read_bytes().hex()
told["own file"] = document._read(sys.argv[2])[1].decode()
print(json.dumps(told))
'''


@pytest.fixture
def portal(session_bus, tmp_path, monkeypatch):
    pytest.importorskip("jeepney")
    program = Path("/usr/libexec/xdg-desktop-portal")
    if not program.exists():
        need("xdg-desktop-portal")
    picture = tmp_path / "Screenshot from 2026.png"
    picture.write_bytes(PNG)
    session_bus.mock_object(BACKEND, PATH, IMPL + "Settings")

    def method(interface, name, takes, gives, code):
        session_bus.call(BACKEND, PATH, "org.freedesktop.DBus.Mock.AddMethod",
                         IMPL + interface, name, takes, gives, code)

    method("Settings", "Read", "ss", "v", "ret = dbus.UInt32(1)")
    method("Settings", "ReadAll", "as", "a{sa{sv}}",
           "ret = {'org.freedesktop.appearance': {'color-scheme': dbus.UInt32(1)}}")
    method("Access", "AccessDialog", "osssssa{sv}", "ua{sv}", "ret = (dbus.UInt32(0), {})")
    method("Screenshot", "Screenshot", "ossa{sv}", "ua{sv}",
           f"ret = (dbus.UInt32(0), {{'uri': {picture.as_uri()!r}}})")
    session_bus.call(BACKEND, PATH, "org.freedesktop.DBus.Mock.AddProperty", IMPL + "Screenshot",
                     "version", "<uint32 2>")
    folder, run, home = tmp_path / "portals", tmp_path / "run", tmp_path / "home"
    folder.mkdir()
    run.mkdir(mode=0o700)
    home.mkdir()
    (folder / "harbor.portal").write_text(
        f"[portal]\nDBusName={BACKEND}\nUseIn=harbor\nInterfaces="
        + "".join(f"{IMPL}{name};" for name in ("Settings", "Access", "Screenshot")) + "\n")
    config = home / ".config" / "xdg-desktop-portal"
    config.mkdir(parents=True)
    for place in (folder, config):
        (place / "portals.conf").write_text("[preferred]\ndefault=harbor\n")
    for name, value in {"XDG_DESKTOP_PORTAL_DIR": folder, "XDG_CURRENT_DESKTOP": "harbor", "HOME": home,
                        "XDG_CONFIG_HOME": home / ".config", "XDG_DATA_HOME": home / ".local/share",
                        "XDG_RUNTIME_DIR": run}.items():
        monkeypatch.setenv(name, str(value))
    log = tmp_path / "portal.log"
    child = Child([program, "--verbose", "--replace"], log=log, env=dict(os.environ))
    try:
        wait_for(lambda: session_bus.owned("org.freedesktop.portal.Desktop"), "the portal", child.process, log)
        yield log
    finally:
        child.stop()


def test_a_service_closed_to_debuggers_can_use_the_portal(portal, tmp_path):
    mine = Path(os.environ["HOME"]) / "notes.txt"
    mine.write_text("invented words")
    done = subprocess.run([sys.executable, "-c", CLOSED, str(tmp_path / "taken.png"), str(mine)],
                          capture_output=True, text=True, timeout=120,
                          env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[3])})
    assert done.returncode == 0, done.stderr[-3000:] + portal.read_text(errors="replace")[-3000:]
    told = json.loads(done.stdout)
    warnings.warn(f"asked directly: version {told['direct version']}; read {told['direct read']}", stacklevel=1)
    assert told["scheme"] == 1 and told["screenshot version"] >= 1
    assert told["note"] == "" and bytes.fromhex(told["bytes"]) == PNG
    assert told["own file"] == "invented words"
