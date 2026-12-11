"""Private D-Bus buses with python-dbusmock services on them."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess

from . import SYSTEM_PYTHON, Child, need, wait_for

# Bus names of the dbusmock templates most parts want.
TEMPLATES = {
    "logind": "org.freedesktop.login1",
    "upower": "org.freedesktop.UPower",
    "networkmanager": "org.freedesktop.NetworkManager",
    "bluez5": "org.bluez",
    "timedated": "org.freedesktop.timedate1",
    "power_profiles_daemon": "net.hadess.PowerProfiles",
    "notification_daemon": "org.freedesktop.Notifications",
    "gnome_screensaver": "org.gnome.ScreenSaver",
}


class Bus:
    """One private bus. ``address`` goes in DBUS_SESSION_BUS_ADDRESS or
    DBUS_SYSTEM_BUS_ADDRESS; nothing here reaches the machine's real buses."""

    def __init__(self, folder: Path, *, system: bool = False):
        need("dbus-daemon", "gdbus")
        self.system, self.folder = system, folder
        self.kind = "system" if system else "session"
        self._children: list[Child] = []
        log = folder / f"{self.kind}-bus.log"
        # A session-type daemon either way: the real system policy would refuse our mocks.
        daemon = Child(["dbus-daemon", "--session", "--nofork", "--print-address=1"], log=log)
        self._children.append(daemon)
        found = wait_for(lambda: re.search(r"^unix:\S+", log.read_text(), re.MULTILINE),
                         "dbus-daemon", daemon.process, log)
        self.address = found.group(0)

    @property
    def env(self) -> dict[str, str]:
        return {f"DBUS_{self.kind.upper()}_BUS_ADDRESS": self.address}

    def mock(self, template: str, parameters: dict | None = None, *, name: str | None = None) -> str:
        """Start a dbusmock template and wait until it owns its name; returns the name."""
        argv = ["--template", template]
        if parameters:
            argv += ["--parameters", json.dumps(parameters)]
        return self._start(name or TEMPLATES[template], argv, template)

    def mock_object(self, name: str, path: str, interface: str) -> str:
        """Start an empty mock; add methods with ``call(..., "org.freedesktop.DBus.Mock.AddMethod")``."""
        return self._start(name, [name, path, interface], name)

    def _start(self, name: str, argv: list[str], label: str) -> str:
        import pytest

        if subprocess.run([SYSTEM_PYTHON, "-c", "import dbusmock"], capture_output=True).returncode:
            from . import LIVE
            (pytest.fail if LIVE else pytest.skip)("not installed here: python3-dbusmock")
        log = self.folder / f"mock-{label}.log"
        child = Child([SYSTEM_PYTHON, "-m", "dbusmock", f"--{self.kind}", *argv], log=log,
                      env={**os.environ, **self.env})
        self._children.append(child)
        wait_for(lambda: self.owned(name), f"dbusmock {label}", child.process, log)
        return name

    def owned(self, name: str) -> bool:
        out = self._gdbus("org.freedesktop.DBus", "/org/freedesktop/DBus",
                          "org.freedesktop.DBus.NameHasOwner", name)
        return out.returncode == 0 and "true" in out.stdout

    def call(self, name: str, path: str, method: str, *args: str) -> str:
        """Call a method with gdbus; arguments are GVariant text. Returns its printed reply."""
        out = self._gdbus(name, path, method, *args)
        if out.returncode:
            raise RuntimeError(out.stderr.strip())
        return out.stdout.strip()

    def _gdbus(self, name: str, path: str, method: str, *args: str):
        return subprocess.run(["gdbus", "call", "--address", self.address, "--dest", name,
                               "--object-path", path, "--method", method, *args],
                              capture_output=True, text=True, timeout=20)

    def stop(self) -> None:
        for child in reversed(self._children):
            child.stop()
