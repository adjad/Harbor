"""Session detection, D-Bus values, window choice and the Linux tool wording."""
from __future__ import annotations

import os
import sys

import pytest

from service.linux import bus
from service.linux.desktop import proc, session, tools, windows
from service.linux.desktop.windows import Window, WindowError
from service.tools import registry, short_descriptions


@pytest.mark.parametrize("env,desktop,wayland", [
    ({"XDG_CURRENT_DESKTOP": "ubuntu:GNOME", "WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}, "gnome", True),
    ({"XDG_CURRENT_DESKTOP": "KDE", "XDG_SESSION_TYPE": "wayland"}, "kde", True),
    ({"XDG_CURRENT_DESKTOP": "Budgie:GNOME", "DISPLAY": ":0"}, "budgie", False),
    ({"XDG_CURRENT_DESKTOP": "XFCE", "DISPLAY": ":0"}, "xfce", False),
    ({"SWAYSOCK": "/run/s", "WAYLAND_DISPLAY": "wayland-1"}, "sway", True),
    ({"HYPRLAND_INSTANCE_SIGNATURE": "x", "WAYLAND_DISPLAY": "wayland-1"}, "hyprland", True),
    ({"NIRI_SOCKET": "/run/n", "WAYLAND_DISPLAY": "wayland-1"}, "niri", True),
    ({"XDG_CURRENT_DESKTOP": "SomethingNew", "DISPLAY": ":0"}, "", False),
    ({}, "", False),
])
def test_the_desktop_is_read_from_the_environment(env, desktop, wayland):
    found = session.detect(env)
    assert (found.desktop, found.wayland) == (desktop, wayland)
    assert found.x11 == (bool(env.get("DISPLAY")) and not wayland)


def test_variants_are_replaced_and_structs_kept():
    assert bus.plain("a{sv}", {"a": ("s", "x"), "b": ("a{sv}", {"c": ("i", 3)})}) == {"a": "x", "b": {"c": 3}}
    # A struct that begins with a string is not a variant.
    assert bus.plain("a(ss)", [("s", "x")]) == [("s", "x")]
    assert bus.plain_body("sa{sv}u", ("n", {"k": ("ay", b"hi")}, 7)) == ("n", {"k": b"hi"}, 7)
    assert bus._types("a{oa{sa{sv}}}(ii)s") == ["a{oa{sa{sv}}}", "(ii)", "s"]


def test_no_session_bus_is_an_error_with_a_sentence():
    with pytest.raises(bus.BusError, match="no D-Bus session bus"):
        bus.address("session", {})
    assert bus.address("session", {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/x"}) == "unix:path=/x"


def test_a_program_gets_its_arguments_as_they_are_and_never_raises():
    nasty = "$(id); `id` 'x' \"y\" && echo"
    # This Python, because Simulation QA's sandbox starts few other programs.
    assert proc.run([sys.executable, "-c", "import sys; sys.stdout.write(sys.argv[1])", nasty]).out == nasty
    assert proc.run(["harbor-no-such-program"]).code == 127
    assert proc.run([sys.executable, "a\0b"]).code == 127
    assert proc.run([sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.1).code == 124


# Names only: an environment is never printed or compared by value, even when a test fails.
_NAMES = "import os, sys; sys.stdout.write(' '.join(sorted(os.environ)))"
_INVENTED = {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/invented/bus", "HARBOR_INVENTED_TOKEN": "invented",
             "DISPLAY": ":7", "XAUTHORITY": "/invented/Xauthority"}


def test_a_clean_environment_replaces_the_services_own(monkeypatch):
    for name, value in _INVENTED.items():
        monkeypatch.setenv(name, value)
    names = set(proc.run([sys.executable, "-c", _NAMES], clean_env=proc.helper_env()).out.split())
    assert "DBUS_SESSION_BUS_ADDRESS" not in names
    assert "HARBOR_INVENTED_TOKEN" not in names
    assert {"DISPLAY", "XAUTHORITY"} <= names
    # The operating system may add its own (macOS adds a text-encoding one), and the Mac's test
    # guard puts itself back into every child Python it starts; nothing else of the service's.
    guard = {"PYTHONPATH"} if "HGUARD_REAL_HOME" in os.environ else set()
    assert not {n for n in names - set(proc.HELPER_ENV_NAMES) - guard
                if not n.startswith(("__CF", "HGUARD_"))}
    # env= still lays a few names over the whole environment.
    names = set(proc.run([sys.executable, "-c", _NAMES], env={"HARBOR_EXTRA": "1"}).out.split())
    assert {"DBUS_SESSION_BUS_ADDRESS", "HARBOR_EXTRA"} <= names


def test_the_helper_environment_keeps_only_what_x11_needs(monkeypatch):
    for name, value in _INVENTED.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("LC_ALL", raising=False)
    kept = proc.helper_env()
    assert set(kept) <= set(proc.HELPER_ENV_NAMES)
    assert {"DISPLAY", "XAUTHORITY"} <= set(kept) and "LC_ALL" not in kept
    assert kept["DISPLAY"] == ":7"


class Desk(windows.Backend):
    name = "Test"
    actions = frozenset({"close", "minimize", "left"})
    limits = {"zoom": "Test can't zoom a window."}

    def __init__(self, *open_windows, stubborn=False):
        self.open, self.stubborn, self.acted = list(open_windows), stubborn, []

    def list(self):
        return list(self.open)

    def act(self, window, action):
        self.acted.append((window.id, action))
        if action == "close" and not self.stubborn:
            self.open = [w for w in self.open if w.id != window.id]


HARBOR = Window("1", app_id="com.harbor.assistant", focused=True)


def test_this_window_is_never_harbors_own():
    desk = Desk(HARBOR, Window("2", app_id="org.gnome.Nautilus"), Window("3", app_id="foot"))
    assert windows.control("close", use=desk) == "Closed Nautilus's window."
    assert desk.acted == [("2", "close")]
    assert windows.control("close", use=Desk(HARBOR)) == "(No app has a window open right now.)"


def test_a_focused_window_comes_before_a_more_recent_one():
    desk = Desk(Window("2", app_id="a"), Window("3", app_id="b", focused=True))
    windows.control("close", use=desk)
    assert desk.acted == [("3", "close")]


def test_what_did_not_happen_is_not_called_done(monkeypatch):
    monkeypatch.setattr(windows, "_SETTLE_SECONDS", 0)
    said = windows.control("close", use=Desk(Window("2"), stubborn=True))
    assert said.startswith("(I asked the window to close, but it is still open.")
    assert windows.control("minimize", use=Desk(Window("2"))).startswith("(I asked Test")
    assert windows.control("zoom", use=Desk(Window("2"))) == "(Test can't zoom a window.)"
    assert windows.control("explode", use=Desk()).startswith("(error: unknown action")

    class Broken(Desk):
        def list(self):
            raise WindowError("Test stopped answering.")
    assert windows.control("close", use=Broken()) == "(Test stopped answering.)"


def test_a_session_without_a_window_interface_says_so():
    assert "not running inside a desktop session" in windows.reason(session.detect({}))
    cosmic = session.detect({"XDG_CURRENT_DESKTOP": "COSMIC", "WAYLAND_DISPLAY": "wayland-0"})
    assert windows.reason(cosmic) == "COSMIC gives other apps no way to list or move windows."


@pytest.fixture
def linux_registry(monkeypatch):
    import copy

    import service.tools  # noqa: F401
    kept = {name: copy.copy(tool) for name, tool in registry.REGISTRY.items()}
    monkeypatch.setattr(registry, "REGISTRY", kept)
    monkeypatch.setattr(short_descriptions, "SHORT", dict(short_descriptions.SHORT))
    tools.install()
    return kept


def test_the_linux_wording_names_no_mac(linux_registry):
    import json
    names = [*tools._REPLACED, *tools._ADDED]
    assert len(names) == 13
    for name in names:
        tool = linux_registry[name]
        text = json.dumps([tool.description, tool.parameters, tool.effective_retrieval_description])
        for word in ("mac", "Mac", "Spotlight", "Desktop.", "Finder", "Safari", "AirDrop"):
            assert word not in text.replace("machine", ""), (name, word)
        assert set(tool.parameters.get("required", [])) <= set(tool.parameters["properties"])


def test_the_short_forms_fit_and_name_no_mac(linux_registry):
    from service.tools.short_descriptions import MAX_LEN, SHORT
    for name in [*tools._REPLACED, *tools._ADDED]:
        assert 0 < len(SHORT[name]) <= MAX_LEN
        assert not {"Mac", "macOS", "Spotlight"} & set(SHORT[name].split()), name


def test_the_added_tools_stay_small(linux_registry):
    # Every schema costs a small model context on each turn that offers it.
    import json
    for name in tools._ADDED:
        tool = linux_registry[name]
        assert len(json.dumps([name, tool.description, tool.parameters])) < 420, name


def test_the_tools_added_on_linux_are_among_the_named_ones(linux_registry, monkeypatch):
    """Foundation's interface test trusts LINUX_ONLY_TOOLS, so only this one catches a typo."""
    from service import hostplatform
    from service.linux.features import system
    added = []
    real = registry.register
    monkeypatch.setattr(registry, "register", lambda name, *rest: added.append(name) or real(name, *rest))
    tools.install()
    assert sorted(added) == ["lock_or_sleep", "media_control", "set_level"]
    assert set(added) <= hostplatform.LINUX_ONLY_TOOLS        # other parts add theirs there too
    assert set(added) <= set(system.TOOLS) and set(added) <= linux_registry.keys()


def test_installing_linux_tools_leaves_the_macs_schemas_alone(linux_registry):
    # The fixture copied each Tool but not its schema: install() must copy before it edits.
    from service.tools import system_extras
    assert "airdrop" not in linux_registry["toggle_setting"].parameters["properties"]["setting"]["enum"]
    assert linux_registry["toggle_setting"].func is not system_extras.toggle_setting


@pytest.mark.parametrize("area", ["system", "files", "screen", "document"])
def test_harbor_doctor_only_looks(area, tmp_path):
    """Each check in a new process and an empty home, as `harbor doctor` runs it."""
    import os
    import subprocess
    import sys
    from pathlib import Path
    script = (
        "import importlib, sys\n"
        "from service import hostplatform\n"
        "hostplatform.IS_LINUX, hostplatform.IS_MACOS = True, False\n"
        f"rows = importlib.import_module('service.linux.features.{area}').doctor()\n"
        "assert not any('check' in row[2] and \"couldn't\" in row[2] for row in rows), rows\n"
        "print('service.tools' in sys.modules)\n")
    home = tmp_path / "home"
    home.mkdir()
    kept = {name: os.environ[name] for name in ("PYTHONPATH", "HGUARD_REAL_HOME") if name in os.environ}
    done = subprocess.run([sys.executable, "-B", "-c", script], capture_output=True, text=True, timeout=60,
                          cwd=Path(__file__).parents[3],
                          env={**kept, "PATH": str(tmp_path / "none"), "HOME": str(home),
                               "HARBOR_HOME": str(home / ".moe"), "MOE_DIR": str(home / ".moe")})
    assert done.returncode == 0, done.stderr[-2000:]
    assert done.stdout.split() == ["False"] and list(home.iterdir()) == []


def test_only_working_choices_are_offered(linux_registry):
    tools.narrow("toggle_setting", "setting", ["wifi"])
    assert linux_registry["toggle_setting"].parameters["properties"]["setting"]["enum"] == ["wifi"]
    tools.narrow("toggle_setting", "setting", [])
    assert linux_registry["toggle_setting"].parameters["properties"]["setting"]["enum"] == ["wifi"]


@pytest.mark.parametrize("app_id, own", [
    ("com.harbor.assistant", True), ("Com.harbor.assistant", True), ("COM.HARBOR.ASSISTANT", True),
    ("com.harbor.assistant.desktop", True), ("Com.Harbor.Assistant.Settings", True),
    ("com.harbor.assistantx", False), ("org.example.harbor", False), ("", False)])
def test_harbors_own_window_is_known_in_any_case(app_id, own):
    from service.linux.desktop.windows import Window
    assert Window("1", app_id).harbor is own
