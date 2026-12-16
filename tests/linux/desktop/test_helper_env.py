"""Harbor's own X11 helpers start with a from-scratch environment and no session bus.
Names only: no test prints or compares an environment's values, even when it fails."""
from __future__ import annotations

import os
import subprocess

from service.linux.desktop import proc, screen
from service.linux.desktop.windows import x11

_INVENTED = {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/invented/bus", "HARBOR_INVENTED_TOKEN": "invented",
             "DISPLAY": ":7", "XAUTHORITY": "/invented/Xauthority"}


def _given(monkeypatch, answer: bytes) -> list[set[str] | None]:
    """Stands in for subprocess.run; keeps the names of each environment a program would get."""
    for name, value in _INVENTED.items():
        monkeypatch.setenv(name, value)
    seen: list[set[str] | None] = []

    def run(argv, **how):
        env = how.get("env")
        seen.append(set(os.environ if env is None else env))
        return subprocess.CompletedProcess(argv, 0, answer, b"")

    monkeypatch.setattr(proc.subprocess, "run", run)
    return seen


def _no_bus(names: set[str]) -> bool:
    return "DBUS_SESSION_BUS_ADDRESS" not in names and "HARBOR_INVENTED_TOKEN" not in names


def test_the_x11_screenshot_helper_gets_no_session_bus(monkeypatch, tmp_path):
    seen = _given(monkeypatch, b'{"ok": true}')
    screen._x11("screen", tmp_path / "shot.png", None)
    assert len(seen) == 1
    assert _no_bus(seen[0])
    assert {"DISPLAY", "XAUTHORITY"} <= seen[0] <= set(proc.HELPER_ENV_NAMES)


def test_the_x11_window_helper_gets_no_session_bus(monkeypatch):
    seen = _given(monkeypatch, b'{"ok": true, "windows": []}')
    x11._helper("windows")
    x11._helper("list")
    assert len(seen) == 2
    assert all(_no_bus(names) for names in seen)
    assert all({"DISPLAY", "XAUTHORITY"} <= names <= set(proc.HELPER_ENV_NAMES) for names in seen)
