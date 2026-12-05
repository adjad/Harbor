"""`harbor` on Linux: the command wrapper's choice of Python, the window's start-up checks,
doctor and the model download messages (no network, no sockets, no GTK needed)."""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "linux"))
from harbor_shell import cli, paths  # noqa: E402
from harbor_shell.client import EXIT_START_FAILED  # noqa: E402

COMMAND = ROOT / "linux" / "bin" / "harbor"
SYSTEM_PYTHON = "/usr/bin/python3"


@pytest.fixture
def entry(monkeypatch):
    """cli.main without touching the real signal handlers or finding a real install."""
    monkeypatch.setattr(signal, "signal", lambda *a: None)
    monkeypatch.setattr(cli.paths, "layout", lambda: object())
    monkeypatch.setattr(os, "umask", lambda mask: 0o022)


def test_window_without_pygobject_says_what_is_missing(entry, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "gi", None)        # `import gi` fails as without python3-gi
    monkeypatch.setenv("DISPLAY", ":0")
    assert cli.main(["window"]) == EXIT_START_FAILED
    err = capsys.readouterr().err
    assert "python3-gi gir1.2-gtk-4.0" in err and sys.executable in err
    assert "`harbor chat` works in a terminal" in err
    assert "Traceback" not in err and len(err.strip().splitlines()) == 1


def test_window_without_a_display_says_so(entry, monkeypatch, capsys):
    from harbor_shell import window
    monkeypatch.setattr(cli, "_has_gtk4", lambda: True)
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    opened = []
    monkeypatch.setattr(window, "run", lambda *a, **kw: opened.append(1) or 0)
    assert cli.main(["window"]) == EXIT_START_FAILED
    assert opened == []
    err = capsys.readouterr().err
    assert "DISPLAY or WAYLAND_DISPLAY is not set" in err and "`harbor chat`" in err


def test_window_opens_when_gtk4_and_a_display_are_there(entry, monkeypatch):
    from harbor_shell import window
    monkeypatch.setattr(cli, "_has_gtk4", lambda: True)
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    monkeypatch.setattr(cli, "_gtk4_load_error", lambda: None)
    monkeypatch.setattr(window, "run", lambda layout, **kw: 0)
    assert cli.main(["window"]) == 0


def test_window_says_so_when_gtk4_is_found_but_will_not_load(entry, monkeypatch, capsys):
    """The Gtk typelib is there, so the early check passes, but one it needs is not."""
    from harbor_shell import window
    gi = types.ModuleType("gi")
    gi.require_version = lambda namespace, version: None
    repository = types.ModuleType("gi.repository")

    def missing(name):
        raise ImportError(f"Typelib file for namespace 'Gdk', version '4.0' not found ({name})")

    repository.__getattr__ = missing
    gi.repository = repository
    monkeypatch.setitem(sys.modules, "gi", gi)
    monkeypatch.setitem(sys.modules, "gi.repository", repository)
    monkeypatch.setattr(cli, "_has_gtk4", lambda: True)
    monkeypatch.setenv("DISPLAY", ":0")
    opened = []
    monkeypatch.setattr(window, "run", lambda *a, **kw: opened.append(1) or 0)
    assert cli.main(["window"]) == EXIT_START_FAILED
    assert opened == []
    err = capsys.readouterr().err
    assert "GTK 4 could not be loaded for " + sys.executable in err and "'Gdk'" in err
    assert "`harbor chat` works in a terminal" in err
    assert "Traceback" not in err and len(err.strip().splitlines()) == 1


def test_doctor_names_the_python_running_the_shell(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "_has_gtk4", lambda: False)
    layout = paths.layout({"HARBOR_ENGINE_DIR": str(tmp_path / "llama")})
    home = tmp_path / "home"
    cli.cmd_doctor(layout, {"HOME": str(home), "HARBOR_HOME": str(home / ".moe"), "DISPLAY": ":0"})
    out = capsys.readouterr().out
    assert f"shell Python: {sys.executable}" in out
    assert f"PyGObject with GTK 4 is missing for {sys.executable} (python3-gi gir1.2-gtk-4.0)" in out


def test_ensure_model_says_when_another_harbor_is_downloading(monkeypatch, tmp_path):
    layout = paths.layout({"HARBOR_ENGINE_DIR": str(tmp_path / "llama")})
    monkeypatch.setattr(cli.paths, "model_path", lambda lock, environ: tmp_path / "m.gguf")
    monkeypatch.setattr(cli.fetch, "verified", lambda dest, asset: False)

    def fetch(asset, dest, *, allowed, progress, waiting):
        waiting()
        return dest
    monkeypatch.setattr(cli.fetch, "fetch", fetch)
    said = []
    assert cli.ensure_model(layout, {}, said.append) == tmp_path / "m.gguf"
    assert any(line.startswith("Another Harbor is already downloading the model. Waiting") for line in said)


# -- bin/harbor ---------------------------------------------------------------------------------

def _fake_install(tmp_path: Path, script: str) -> Path:
    """A package tree whose shell prints the arguments it was given."""
    root = tmp_path / "install"
    (root / "bin").mkdir(parents=True)
    command = root / "bin" / "harbor"
    command.write_text(script)
    command.chmod(0o755)
    shell = root / "lib" / "harbor" / "shell" / "harbor_shell"
    shell.mkdir(parents=True)
    (shell / "__init__.py").write_text("")
    (shell / "__main__.py").write_text("import json, sys\nprint('shell', json.dumps(sys.argv[1:]))\n")
    return command


def _stub_python(tmp_path: Path) -> Path:
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    stub = stubs / "python3"
    stub.write_text('#!/bin/sh\necho "stub $*"\n')
    stub.chmod(0o755)
    return stubs


def _run(command: Path, stubs: Path, *arguments: str) -> subprocess.CompletedProcess:
    env = {"PATH": f"{stubs}:/usr/bin:/bin", "HOME": str(command.parents[2])}
    return subprocess.run([str(command), *arguments], capture_output=True, text=True, env=env, timeout=60)


def _wrapper_tools_refusal() -> str | None:
    for tool in ("readlink", "dirname"):
        if shutil.which(tool, path="/usr/bin:/bin") is None:
            return f"needs {tool}"
    try:
        subprocess.run(["readlink", "-f", "/"], check=True, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return "needs readlink -f"
    return None


def test_command_runs_on_the_system_python_before_one_earlier_in_path(tmp_path):
    reason = _wrapper_tools_refusal()
    if reason:
        pytest.skip(reason)
    if not os.access(SYSTEM_PYTHON, os.X_OK):
        pytest.skip(f"needs {SYSTEM_PYTHON}")
    try:
        subprocess.run([SYSTEM_PYTHON, "-I", "-c", "pass"], check=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        pytest.skip(f"{SYSTEM_PYTHON} does not run here")
    command = _fake_install(tmp_path, COMMAND.read_text())
    result = _run(command, _stub_python(tmp_path), "window", "two words")
    assert result.returncode == 0, result.stderr
    assert "stub" not in result.stdout
    assert result.stdout.strip() == "shell " + json.dumps(["window", "two words"])


def test_command_falls_back_to_the_first_python_in_path(tmp_path):
    reason = _wrapper_tools_refusal()
    if reason:
        pytest.skip(reason)
    # The same script on a system without /usr/bin/python3.
    absent = str(tmp_path / "absent" / "python3")
    script = COMMAND.read_text()
    for code in (f"[ -x {SYSTEM_PYTHON} ]", f"exec {SYSTEM_PYTHON} "):
        assert script.count(code) == 1
        script = script.replace(code, code.replace(SYSTEM_PYTHON, absent))
    command = _fake_install(tmp_path, script)
    result = _run(command, _stub_python(tmp_path), "chat")
    assert result.returncode == 0, result.stderr
    shell_dir = command.resolve().parents[1] / "lib" / "harbor" / "shell"
    assert result.stdout.startswith("stub -I -c ")
    assert result.stdout.rstrip("\n").endswith(f" {shell_dir} chat")
