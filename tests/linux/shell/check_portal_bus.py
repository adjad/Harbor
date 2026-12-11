"""A protected card and the real xdg-desktop-portal. The card keeps its /proc entry closed to other
programs, and the portal refuses a caller whose entry it cannot open. Needs python3-gi, dbus-daemon
and xdg-desktop-portal with its GTK backend."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
PORTAL = Path("/usr/libexec/xdg-desktop-portal")
if not PORTAL.exists():
    pytest.skip("xdg-desktop-portal is not installed", allow_module_level=True)

# One process that closes itself off as the card does, then asks both ways.
CARD = r"""
import ctypes, json, os, sys
sys.path.insert(0, sys.argv[1])
from gi.repository import Gio, GLib
from harbor_shell.surface import hotkeys, portal_bus
if sys.argv[2] == "closed":
    assert ctypes.CDLL(None).prctl(4, 0, 0, 0, 0) == 0      # PR_SET_DUMPABLE
def ask(bus):
    try:
        return bus.call_sync("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
            "org.freedesktop.portal.Settings", "Read",
            GLib.Variant("(ss)", ("org.freedesktop.appearance", "color-scheme")), None, 0, 20000, None).get_type_string()
    except GLib.Error as error:
        return error.message
made = portal_bus.connections(2)
told = {"direct": ask(hotkeys.own_connection(None)), "helper": [ask(bus) for bus in made],
        "names": len({bus.get_unique_name() for bus in made}), "pid": portal_bus._held[0][0].pid if made else 0}
print(json.dumps(told), flush=True)
sys.stdin.read()
"""


@pytest.fixture(scope="module")
def session(tmp_path_factory):
    home = tmp_path_factory.mktemp("portal")
    run = home / "run"
    run.mkdir(mode=0o700)
    env = {**os.environ, "HOME": str(home), "XDG_RUNTIME_DIR": str(run), "XDG_CURRENT_DESKTOP": "GNOME",
           "XDG_CONFIG_HOME": str(home / "config"), "XDG_DATA_HOME": str(home / "data"), "GTK_A11Y": "none"}
    (home / "config/xdg-desktop-portal").mkdir(parents=True)
    (home / "config/xdg-desktop-portal/portals.conf").write_text("[preferred]\ndefault=gtk\n")
    bus = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1"], env=env,
                           stdout=subprocess.PIPE, text=True)
    env["DBUS_SESSION_BUS_ADDRESS"] = bus.stdout.readline().strip()
    portal = subprocess.Popen([str(PORTAL), "--verbose"], env=env, stdout=subprocess.DEVNULL,
                              stderr=(home / "portal.log").open("w"))
    for _ in range(100):
        owned = subprocess.run(["gdbus", "call", "--session", "--dest", "org.freedesktop.DBus", "--object-path",
                                "/org/freedesktop/DBus", "--method", "org.freedesktop.DBus.NameHasOwner",
                                "org.freedesktop.portal.Desktop"], env=env, capture_output=True, text=True)
        if "true" in owned.stdout:
            break
        time.sleep(0.2)
    else:
        pytest.fail("the portal did not start: " + (home / "portal.log").read_text()[-2000:])
    yield env
    for process in (portal, bus):
        process.terminate()
        process.wait(10)


def ask(env, how):
    card = subprocess.Popen([sys.executable, "-c", CARD, str(ROOT / "linux"), how], env=env, text=True,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    return card, json.loads(card.stdout.readline())


def gone(pid) -> bool:
    for _ in range(50):
        if not Path(f"/proc/{pid}").exists():
            return True
        time.sleep(0.1)
    return False


def test_an_ordinary_program_is_answered_either_way(session):
    card, told = ask(session, "open")
    card.communicate("")
    assert told["direct"].startswith("(") and all(one.startswith("(") for one in told["helper"])
    assert told["names"] == 2


def test_a_protected_card_is_refused_unless_it_goes_through_the_helper(session):
    card, told = ask(session, "closed")
    card.communicate("")
    assert "not allowed" in told["direct"], told        # or this check proves nothing
    assert len(told["helper"]) == 2 and all(one.startswith("(") for one in told["helper"]), told


def test_the_helper_ends_with_the_card_however_it_ends(session):
    card, told = ask(session, "closed")
    assert Path(f"/proc/{told['pid']}").exists()
    card.kill()
    card.wait()
    assert gone(told["pid"])


def test_no_helper_and_no_bus_leave_the_plain_way(session):
    sys.path.insert(0, str(ROOT / "linux"))
    from harbor_shell.surface import portal_bus

    assert portal_bus.opened(2, {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/nowhere/bus"}) == []
    assert portal_bus.opened(2, {"DBUS_SESSION_BUS_ADDRESS": "tcp:host=localhost,port=1"}) == []
    assert portal_bus._held == []
