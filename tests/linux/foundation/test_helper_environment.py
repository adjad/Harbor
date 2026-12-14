"""Harbor's own Python helpers get no session bus, except the two that need it.

docs/linux/DESIGN.md, "Same-account trust": the keyring has no per-app access list, so any
program of this account that can reach the session bus can ask it for every Harbor secret.
Model-run code is jailed without it; this keeps Harbor's own helpers without it too. Only the
portal child (desktop dialogs) and the vault helper (the vault key is in the keyring) keep it.

Every helper the service starts with this Python is listed in HELPERS; a new one fails
test_every_helper_is_listed until it is placed. Each is then run with a stand-in in place of
the program, and the environment it would get is checked. Every address here is invented.
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
# The launcher is imported as `harbor_shell`, from linux/, as the shell's own tests do: another
# test may leave a different `linux` module in sys.modules, so `linux.harbor_shell` can't be relied on.
if str(ROOT / "linux") not in sys.path:
    sys.path.insert(0, str(ROOT / "linux"))
BUS = "DBUS_SESSION_BUS_ADDRESS"
INVENTED = "unix:path=/run/user/4242/hb-invented-bus"

# file -> what its helper is, and whether it keeps the session bus.
HELPERS = {
    "service/linux/bus.py": ("the portal child", True),
    "service/linux/sandbox.py": ("harbor-jail, which drops the bus before it runs anything", False),
    "service/documents.py": ("the document reader children", False),
    "service/linux/desktop/screen.py": ("the X11 screenshot helper", False),
    "service/linux/desktop/windows/x11.py": ("the X11 window helper", False),
    "service/linux/voice/engine.py": ("the speech processes, in harbor-jail", False),
}


def started_with_this_python() -> set[str]:
    """Files under service/ with an argv that starts with sys.executable."""
    found = set()
    for path in sorted((ROOT / "service").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.List) and node.elts:
                first = node.elts[0]
                if (isinstance(first, ast.Attribute) and first.attr == "executable"
                        and isinstance(first.value, ast.Name) and first.value.id == "sys"):
                    found.add(path.relative_to(ROOT).as_posix())
    return found


def test_every_helper_is_listed():
    assert started_with_this_python() == set(HELPERS), "place the new helper in HELPERS"


@pytest.fixture
def given(monkeypatch):
    """Each program the code would start: (the helper's file name, whether it gets the bus)."""
    monkeypatch.setenv(BUS, INVENTED)
    started: list[tuple[str, bool]] = []

    def run(argv, *args, env=None, **kwargs):
        # Only the helper's name and a yes/no: never the environment, which holds real values.
        started.append((Path(str(argv[2])).name, BUS in (os.environ if env is None else env)))
        return subprocess.CompletedProcess(argv, 0, b'{"ok": true}', b"")
    monkeypatch.setattr(subprocess, "run", run)
    return started


def test_the_x11_screenshot_helper_gets_no_session_bus(given, tmp_path):
    from service.linux.desktop import screen
    screen._x11("screen", tmp_path / "shot.png", None)
    assert given == [("x11_helper.py", False)], "the helper would get DBUS_SESSION_BUS_ADDRESS"


def test_the_x11_window_helper_gets_no_session_bus(given):
    from service.linux.desktop.windows import x11
    x11._helper("list")
    assert given == [("x11_helper.py", False)], "the helper would get DBUS_SESSION_BUS_ADDRESS"


def test_the_document_children_get_a_fresh_environment():
    from service import documents
    assert BUS not in documents._CHILD_ENV and set(documents._CHILD_ENV) <= {"PATH", "LANG", "PYTHONDONTWRITEBYTECODE"}


def test_the_speech_processes_get_no_session_bus(monkeypatch):
    """They start from proc.helper_env, keeping only the locale."""
    from service.linux.voice import engine
    monkeypatch.setenv(BUS, INVENTED)
    assert BUS not in engine._environment() and set(engine._environment()) <= {
        "PATH", "OMP_WAIT_POLICY", "LANG", "LC_ALL", "LC_CTYPE"}


def test_the_jail_drops_the_bus_before_it_runs_anything():
    import importlib.util
    spec = importlib.util.spec_from_file_location("harbor_jail_for_test", ROOT / "linux/jail/harbor_jail.py")
    jail = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(jail)
    assert {BUS, "DBUS_STARTER_ADDRESS"} <= set(jail._SESSION)


@pytest.mark.parametrize("where", ["service.engine.linux.process", "harbor_shell.launcher"])
def test_the_engine_gets_no_session_bus(where):
    import importlib
    module = importlib.import_module(where)
    assert BUS not in module.engine_environment({BUS: INVENTED, "PATH": "/usr/bin", "HOME": "/home/sam"})


def test_the_two_that_keep_it_do():
    """The portal child and the vault helper: without the bus, desktop dialogs and a keyring
    vault never work. If either stops needing it, take it out of this rule too."""
    from service.linux import bus
    from harbor_shell import launcher
    assert BUS in bus._PORTAL_ENV
    assert launcher.vault_environment({BUS: INVENTED}, None).get(BUS) == INVENTED
