"""Every desktop tool on GNOME, KDE, Sway, Hyprland and X11: it works, or it is hidden with a
plain reason that says what would make it work. Never an error, never a tool left out."""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import types

import pytest

from service.linux import bus
from service.linux.desktop import clipboard, levels, power, shell, wayland_globals
from service.linux.desktop import session as sessions
from service.linux.desktop import tools as desktop_tools
from service.linux.desktop import watch as watching
from service.linux.features import document, files, screen, system
from tests.linux.desktop.fakes import FakeBus, Programs, session, use_buses

DESKTOPS = {"gnome": session("gnome"), "kde": session("kde"), "sway": session("sway"),
            "hyprland": session("hyprland"), "x11": session("xfce", wayland=False)}
TOOLS = {"open_app", "quit_app", "list_running_apps", "window_control", "clipboard_read",
         "clipboard_write", "media_control", "toggle_setting", "set_level", "lock_or_sleep",
         "system_status", "screen_capture", "find_files", "organize_files"}
# Off everywhere until the safety rules that make Harbor ask first are merged.
WAITING = {"clipboard_read", "lock_or_sleep"}     # hidden when their switch is off
NOT_LINUX = re.compile(r"\b(Mac|macOS|Apple|notch|Spotlight|Finder)\b")
FEATURES = (system, files, screen, document)


@pytest.fixture(autouse=True)
def _nothing_known(monkeypatch):
    for feature in FEATURES:
        if hasattr(feature, "watch"):
            monkeypatch.setattr(feature.watch, "_found", None)


@pytest.fixture(params=sorted(DESKTOPS))
def desktop(request, monkeypatch, tmp_path):
    found = DESKTOPS[request.param]
    monkeypatch.setattr(sessions, "detect", lambda environ=None: found)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "share"))
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path / "none"))
    monkeypatch.setattr(levels, "BACKLIGHT", tmp_path / "backlight")
    monkeypatch.setattr(desktop_tools, "narrow", lambda *a: None)
    return request.param


def states() -> dict[str, str]:
    out: dict[str, str] = {}
    for feature in FEATURES:
        if hasattr(feature, "watch"):
            feature.watch.refresh()
        found = feature.tools()
        assert not out.keys() & found.keys()
        out |= found
    return out


def check(found: dict[str, str]) -> None:
    assert found.keys() == TOOLS
    for feature in FEATURES:
        for row in feature.doctor():
            assert row[1] in ("ok", "limited", "missing") and row[0] and row[2].endswith("."), row
            assert not NOT_LINUX.search(row[2]), row
    for name, reason in found.items():
        if reason:
            assert reason[0].isupper() and reason.endswith(".") and "(" != reason[0], (name, reason)
            assert not NOT_LINUX.search(reason), (name, reason)


def test_a_bare_desktop_hides_what_cannot_work_and_says_why(desktop, monkeypatch):
    Programs(monkeypatch)
    use_buses(monkeypatch)
    monkeypatch.setattr(wayland_globals, "names", lambda environ=None: frozenset())
    monkeypatch.setattr(shell, "available", lambda: False)
    monkeypatch.setattr(bus, "has_name", lambda *a, **k: False)
    monkeypatch.setattr(bus, "portal_version", lambda *a, **k: 0)
    found = states()
    check(found)
    for name in ("open_app", "window_control", "clipboard_write", "media_control", "toggle_setting", "set_level"):
        assert found[name], name
    for name in ("system_status", "find_files", "organize_files"):
        assert found[name] == "", name


def _equipped(name, monkeypatch, tmp_path):
    apps = tmp_path / "share" / "applications"
    apps.mkdir(parents=True)
    (apps / "org.example.Notes.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Example Notes\nExec=example-notes\n")
    panel = tmp_path / "backlight" / "panel"
    panel.mkdir(parents=True)
    (panel / "max_brightness").write_text("100")
    (panel / "type").write_text("firmware")
    Programs(monkeypatch, {
        ("swaymsg",): "{}", ("hyprctl",): "{}",
        (os.path.basename(sys.executable),): json.dumps({"windows": []}),
        ("gsettings", "list-keys"): "color-scheme show-banners screen-reader-enabled",
    }, installed={"wpctl", "grim", "slurp", "wl-copy", "wl-paste", "xclip", "maim", "gio", "orca",
                  "plasma-apply-colorscheme"})
    own = FakeBus(methods={
        ("org.gnome.Shell", "com.harbor.assistant.Windows1", "List"): ("[]",),
        ("org.freedesktop.Notifications", "org.freedesktop.Notifications",
         "GetServerInformation"): ("gnome-shell", "GNOME", "48", "1.2")}, names={"org.kde.KWin"})
    use_buses(monkeypatch, own, FakeBus(names={"org.freedesktop.NetworkManager", "org.bluez",
                                              "org.freedesktop.login1"}))
    monkeypatch.setattr(bus, "has_name", lambda *a, **k: True)
    monkeypatch.setattr(bus, "portal_version", lambda *a, **k: 2)
    wlr = {"zwlr_screencopy_manager_v1", "zwlr_data_control_manager_v1"}
    monkeypatch.setattr(wayland_globals, "names", lambda environ=None: frozenset(
        wlr if name in ("sway", "hyprland") else ()))
    monkeypatch.setattr(shell, "available", lambda: True)


def test_an_equipped_desktop_offers_everything(desktop, monkeypatch, tmp_path):
    _equipped(desktop, monkeypatch, tmp_path)
    found = states()
    check(found)
    assert not {name: reason for name, reason in found.items() if reason}


def test_with_a_rule_switched_off_its_tool_is_hidden(desktop, monkeypatch, tmp_path):
    _equipped(desktop, monkeypatch, tmp_path)
    monkeypatch.setattr(clipboard, "READ_ASKS", False)
    monkeypatch.setattr(power, "LOCK_NEEDS_ASKING", False)
    monkeypatch.setattr(power, "SLEEP_ASKS", False)
    found = states()
    check(found)
    assert {name for name, reason in found.items() if reason} == WAITING


def test_a_probe_that_breaks_hides_its_tool_and_nothing_else(desktop, monkeypatch, tmp_path):
    _equipped(desktop, monkeypatch, tmp_path)

    def broken(*_a, **_k):
        raise RuntimeError("boom")
    monkeypatch.setattr(clipboard, "available", broken)
    monkeypatch.setattr(levels, "available", broken)
    found = states()
    check(found)
    assert {name for name, reason in found.items() if reason} == {"clipboard_read", "clipboard_write", "set_level"}


def test_this_list_is_every_tool_the_desktop_part_installs():
    assert set(desktop_tools._REPLACED) | set(desktop_tools._ADDED) | {"organize_files"} == TOOLS


def test_before_the_first_look_tools_answer_at_once_and_nothing_is_run(monkeypatch):
    programs = Programs(monkeypatch)
    found = {**system.tools(), **files.tools(), **screen.tools()}
    assert found.keys() == TOOLS and not programs.calls
    assert found["set_level"] == watching.CHECKING and found["find_files"] == ""


def test_the_service_looks_once_tells_what_changed_and_looks_again(monkeypatch):
    answers = iter([watching.Found({"t": "No."}), watching.Found({"t": "No."}), RuntimeError("boom"),
                    watching.Found({"t": ""})])
    told, started = [], []

    def probe():
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer
    watch = watching.Watch("system", ("t",), probe)
    fake = types.SimpleNamespace(changed=lambda area: told.append((area, watch.tools())),
                                 background=lambda work, name: started.append((work, name)))
    monkeypatch.setitem(sys.modules, "service.linux.capabilities", fake)
    monkeypatch.setattr("service.linux.capabilities", fake, raising=False)
    monkeypatch.setattr(watching, "AGAIN_SECONDS", 0)
    watch.start()
    (work, name), = started
    with pytest.raises(BaseException):           # the answers run out: StopIteration ends the test's loop
        asyncio.run(asyncio.wait_for(work, 2))
    assert name == "desktop-system"
    assert told == [("system", {"t": "No."}), ("system", {"t": ""})]
