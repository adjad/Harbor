"""harbor doctor: distributions, commands, and rows from the service's areas."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
for folder in ("linux", "linux/doctor"):
    if str(ROOT / folder) not in sys.path:
        sys.path.insert(0, str(ROOT / folder))

from harbor_doctor import LIMITED, MISSING, OK, Row, __main__ as doctor, checks, distro  # noqa: E402


def _system(tmp_path, text: str) -> Path:
    (tmp_path / "etc").mkdir(exist_ok=True)
    (tmp_path / "etc" / "os-release").write_text(text)
    return tmp_path


@pytest.mark.parametrize("text, family, command", [
    ('ID=ubuntu\nID_LIKE=debian\nPRETTY_NAME="Ubuntu 24.04.4 LTS"', "debian", "sudo apt install wl-clipboard libglib2.0-bin"),
    ('ID=linuxmint\nID_LIKE="ubuntu debian"', "debian", "sudo apt install wl-clipboard libglib2.0-bin"),
    ("ID=fedora", "fedora", "sudo dnf install wl-clipboard glib2"),
    ('ID="almalinux"\nID_LIKE="rhel centos fedora"', "fedora", "sudo dnf install wl-clipboard glib2"),
    ('ID="opensuse-tumbleweed"\nID_LIKE="opensuse suse"', "suse", "sudo zypper install wl-clipboard glib2-tools"),
    ("ID=endeavouros\nID_LIKE=arch", "arch", "sudo pacman -S --needed wl-clipboard glib2"),
    ("ID=nixos", None, ""),
])
def test_each_distribution_gets_its_own_command(tmp_path, text, family, command):
    found = distro.detect(_system(tmp_path, text))
    assert found.family == family
    assert found.command(["wl-copy", "gio", "wl-copy", "never-heard-of-it"]) == command


def test_an_image_based_system_layers_packages(tmp_path):
    (tmp_path / "run").mkdir()
    (tmp_path / "run" / "ostree-booted").write_text("")
    found = distro.detect(_system(tmp_path, "ID=fedora"))
    assert found.command(["grim"]) == "rpm-ostree install grim"


def test_every_entry_names_a_package_for_each_family():
    for want, names in distro.PACKAGES.items():
        assert len(names) == len(distro.FAMILIES), want


def _fake_gtk(monkeypatch, *, bridge: bool, pycairo: bool = True, gtk: bool = True):
    """A PyGObject with or without its cairo bridge, GTK and pycairo, and nothing real loaded."""
    import types
    gi = types.ModuleType("gi")
    gi.require_version = lambda name, version: None if gtk else (_ for _ in ()).throw(ValueError(name))

    def require_foreign(name):
        if not (bridge and pycairo):
            raise ImportError(f"could not find foreign type {name}")
    gi.require_foreign = require_foreign
    modules = {"gi": gi, "gi.repository": types.ModuleType("gi.repository")}
    if gtk:
        modules |= {"gi.repository.Gtk": types.ModuleType("Gtk"), "gi.repository.Adw": types.ModuleType("Adw")}
    for name in ("gi.repository.Gtk", "gi.repository.Adw", "cairo"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    if pycairo:
        modules["cairo"] = types.ModuleType("cairo")
    else:
        monkeypatch.setitem(sys.modules, "cairo", None)       # import cairo raises ImportError
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)


SCREEN = {"WAYLAND_DISPLAY": "wayland-9", "XDG_CURRENT_DESKTOP": "GNOME"}


def test_the_window_needs_pygobjects_cairo_bridge(monkeypatch):
    _fake_gtk(monkeypatch, bridge=True)
    assert [row.state for row in checks.window(SCREEN)] == [OK]
    _fake_gtk(monkeypatch, bridge=False)
    (row,) = checks.window(SCREEN)
    assert (row.state, row.wants) == (MISSING, ("gi-cairo",))
    assert row.text.startswith("Harbor's window needs PyGObject's cairo support to draw.")
    assert [distro.Distro(family, family).command(row.wants) for family in distro.FAMILIES] == ["sudo apt install python3-gi-cairo", "sudo dnf install python3-gobject",
                                       "sudo zypper install python3-gobject-cairo", "sudo pacman -S --needed python-gobject"]


def test_without_pycairo_both_parts_are_named_once(monkeypatch):
    _fake_gtk(monkeypatch, bridge=True, pycairo=False)
    (row,) = checks.window(SCREEN)
    assert row.wants == ("cairo", "gi-cairo")
    assert distro.Distro("Ubuntu", "debian").command(row.wants) == "sudo apt install python3-gi-cairo"
    assert distro.Distro("Fedora", "fedora").command(row.wants) == "sudo dnf install python3-cairo python3-gobject"


def test_missing_gtk_keeps_its_own_sentence(monkeypatch):
    _fake_gtk(monkeypatch, bridge=False, gtk=False)
    (row,) = checks.window(SCREEN)
    assert row.text.startswith("Harbor's window needs GTK 4 and libadwaita.")
    assert row.wants == ("Gtk-4.0", "Adw-1", "gi-cairo")


def _layout(tmp_path, monkeypatch, areas: dict[str, str]):
    """A backend holding only feature files, run by this Python."""
    folder = tmp_path / "backend" / "service" / "linux" / "features"
    folder.mkdir(parents=True)
    for package in (folder, folder.parent, folder.parent.parent):
        (package / "__init__.py").write_text("")
    for name, text in areas.items():
        (folder / f"{name}.py").write_text(text)

    class Layout:
        backend_root, site_packages, python = tmp_path / "backend", None, Path(sys.executable)
    return Layout


def test_areas_answer_for_themselves_and_one_fault_hides_nothing(tmp_path, monkeypatch):
    layout = _layout(tmp_path, monkeypatch, {
        "system": 'AREA = "system"\ndef doctor():\n    print("noise")\n    return ['
                  '("Clipboard", "limited", "Copy works only inside Harbor.", ("wl-copy",)),'
                  '("Volume", "ok", "Works."), ("Odd", "perhaps", "Not a state."), ("Short",)]\n',
        "mail": "raise RuntimeError('no account kim@example.test in /home/kim/Mail')\n",
        "late": 'AREA = "late"\ndef doctor():\n    raise OSError(2, "gone", "/home/kim/secret")\n',
        "quiet": 'AREA = "quiet"\n',
        "cold": 'known = "missing"\ndef probe():\n    global known\n    known = "ok"\n'
                'def doctor():\n    return [("Looked", known, "Looked first.")]\n',
        "text": 'AREA = "text"\ndef doctor():\n    return [("One", "missing", "A bare name.", "grim")]\n'})
    rows = checks.features(layout, {"PATH": "/usr/bin"})
    assert Row("System", "Clipboard", LIMITED, "Copy works only inside Harbor.", ("wl-copy",)) in rows
    assert Row("System", "Volume", OK, "Works.") in rows
    assert Row("Text", "One", MISSING, "A bare name.", ("grim",)) in rows
    assert [row.group for row in rows if "stopped early" in row.text] == ["Late", "Mail"]
    # The kind of fault, never its own words: they may hold a name, an address or a path.
    assert [row.text for row in rows if "stopped early" in row.text] == [
        "This check stopped early (FileNotFoundError).", "This check stopped early (RuntimeError)."]
    assert not any("kim" in row.text for row in rows)
    assert Row("Cold", "Looked", OK, "Looked first.") in rows
    assert len(rows) == 6


def _run(monkeypatch, capsys, rows, *argv, system=distro.Distro("Test Linux", "debian")):
    monkeypatch.setattr(doctor.checks, "everything", lambda layout, environ: rows)
    monkeypatch.setattr(doctor.distro, "detect", lambda: system)
    code = doctor.main(list(argv), {"HARBOR_HOME": "/nonexistent"})
    return code, capsys.readouterr().out


GOOD = Row("Harbor", "Engine", OK, "Ready.")
CLIP = Row("System", "Clipboard", LIMITED, "Copy works only inside Harbor.", ("wl-copy",))
DEAD = Row("Harbor", "Package", MISSING, "Parts are missing.", needed=True)


def test_exit_code_says_whether_harbor_can_run(monkeypatch, capsys):
    assert _run(monkeypatch, capsys, [GOOD])[0] == 0
    assert _run(monkeypatch, capsys, [GOOD, CLIP])[0] == 0
    assert _run(monkeypatch, capsys, [GOOD, DEAD])[0] == 1


def test_what_each_form_prints(monkeypatch, capsys):
    _, full = _run(monkeypatch, capsys, [GOOD, CLIP])
    assert "Ready." in full and "To add what is missing, run:\n  sudo apt install wl-clipboard" in full
    _, brief = _run(monkeypatch, capsys, [GOOD, CLIP], "--brief")
    assert "Ready." not in brief and "Clipboard" in brief
    assert _run(monkeypatch, capsys, [GOOD], "--brief")[1] == "This computer has everything Harbor uses.\n"
    assert _run(monkeypatch, capsys, [GOOD, CLIP], "--missing-command")[1] == "sudo apt install wl-clipboard\n"
    assert _run(monkeypatch, capsys, [GOOD], "--missing-command")[1] == ""
    answer = json.loads(_run(monkeypatch, capsys, [GOOD, CLIP], "--json")[1])
    assert answer["command"] == "sudo apt install wl-clipboard" and len(answer["rows"]) == 2


def test_an_unknown_distribution_gets_names_a_person_can_search_for(monkeypatch, capsys):
    row = Row("Desktop", "Window", MISSING, "Needs GTK.", ("gi", "Gtk-4.0"))
    _, text = _run(monkeypatch, capsys, [row], system=distro.Distro("Other Linux", None))
    assert "Install these with your package manager: PyGObject, GTK 4" in text


def _as_a_program(tmp_path, home) -> subprocess.CompletedProcess:
    """`harbor doctor --json` in a home of its own, under Ubuntu's umask 002."""
    run = tmp_path / "run"
    run.mkdir(mode=0o700)
    return subprocess.run(
        [sys.executable, "-c", "import os, runpy, sys; os.umask(0o002); sys.argv[1:] = ['--json'];"
                               "runpy.run_module('harbor_doctor', run_name='__main__')"],
        env={"HARBOR_HOME": str(home), "HOME": str(tmp_path), "XDG_RUNTIME_DIR": str(run), "PATH": "/usr/bin:/bin",
             "LANG": "C.UTF-8", "PYTHONPATH": f"{ROOT / 'linux'}{os.pathsep}{ROOT / 'linux' / 'doctor'}"},
        capture_output=True, text=True, timeout=120)


@pytest.mark.parametrize("before, state, words", [
    (None, "ok", "Harbor will keep your data in ~/.moe."),
    (0o700, "ok", "Your data is in ~/.moe, closed to other accounts."),
    (0o755, "limited", "Other accounts on this computer may be able to open ~/.moe."),
    (0o775, "missing", "Harbor will not start: ~/.moe must be a directory of this user that only this user can "
                       "write. Other accounts can change it now; close it with: chmod 700 ~/.moe"),
])
def test_doctor_looks_at_the_data_folder_and_changes_nothing(tmp_path, before, state, words):
    home = tmp_path / ".moe"
    if before:
        home.mkdir()
        home.chmod(before)
    run = _as_a_program(tmp_path, home)
    row = next(row for row in json.loads(run.stdout)["rows"] if row["name"] == "Private folder")
    assert row["state"] == state and row["text"].startswith(words), run.stderr
    # What people paste in a bug report does not say who they are.
    assert str(tmp_path) not in run.stdout
    assert not os.listdir(tmp_path / "run")
    if before is None:
        assert not home.exists()
    else:
        assert home.stat().st_mode & 0o777 == before and not os.listdir(home)


def test_doctor_writes_nothing_beside_the_model(tmp_path, monkeypatch):
    model = tmp_path / "model.gguf"
    model.write_bytes(b"model")
    from harbor_shell.lock import Asset
    import hashlib
    asset = Asset(name="model.gguf", url="https://example.test/m", sha256=hashlib.sha256(b"model").hexdigest(), size=5)
    assert checks.fetch.verified(model, asset, remember=False)
    assert os.listdir(tmp_path) == ["model.gguf"]
    asked = {}
    monkeypatch.setattr(checks.fetch, "verified", lambda *_a, **how: asked.update(how) or True)
    checks.harbor(checks.paths.layout({}), {"HARBOR_HOME": str(tmp_path)})
    assert asked == {"remember": False}


def test_doctor_says_when_it_reads_the_whole_model(tmp_path, monkeypatch, capsys):
    import dataclasses
    import hashlib
    layout = checks.paths.layout({})
    environ = {"HARBOR_HOME": str(tmp_path)}
    model = checks.paths.model_path(layout.lock(), environ)
    model.parent.mkdir(parents=True)
    model.write_bytes(b"model")
    asset = dataclasses.replace(layout.lock().model_asset(), size=5, sha256=hashlib.sha256(b"model").hexdigest())
    monkeypatch.setattr(type(layout.lock()), "model_asset", lambda self: asset)

    def said() -> str:
        checks.harbor(layout, environ)
        out, err = capsys.readouterr()
        assert out == ""
        return err

    assert "Checking the model file" in said()
    assert checks.fetch.verified(model, asset)      # Harbor's own start leaves the record
    assert said() == ""
    model.write_bytes(b"part")                      # an unfinished download is told by its size
    assert said() == ""


@pytest.mark.parametrize("data", ["home", "elsewhere"])
@pytest.mark.parametrize("state", ["absent", 0o700, 0o750, 0o755, 0o705, 0o770, 0o775, 0o707, 0o757, 0o777,
                                   "file", "link"])
def test_doctor_and_the_launcher_agree_on_the_home_folder(tmp_path, state, data):
    """Whatever ~/.moe is, `harbor doctor` calls it a problem exactly when the launcher
    refuses to start, in the launcher's own words, and one others can write gets the fix."""
    from harbor_shell.launcher import LaunchError, credential_generation
    moe = tmp_path / ".moe"
    if state == "file":
        moe.write_text("a file")
    elif state == "link":
        (tmp_path / "real").mkdir(mode=0o700)
        moe.symlink_to(tmp_path / "real")
    elif state != "absent":
        moe.mkdir()
        moe.chmod(state)
    environ = {"HOME": str(tmp_path), "HARBOR_HOME": str(moe if data == "home" else tmp_path / "data")}
    row = checks.data_folder(environ)
    try:
        credential_generation(tmp_path)
        refused = None
    except LaunchError as error:
        refused = str(error)
    writable = isinstance(state, int) and bool(state & 0o022)
    assert (refused is not None) == (writable or state in ("file", "link"))
    if refused is None:
        assert row.state != MISSING, row.text
    else:
        assert row.state == MISSING and row.needed and row.text == f"Harbor will not start: {refused}"
    if writable:
        assert refused.endswith(f"close it with: chmod 700 {moe}")
        assert checks.without_home(row.text, environ).endswith("close it with: chmod 700 ~/.moe")
    if isinstance(state, int):
        assert moe.stat().st_mode & 0o777 == state        # both only look


def test_a_data_folder_harbor_cannot_use_is_missing_not_fine(tmp_path, monkeypatch):
    folder = tmp_path / "data"
    folder.write_text("a file")
    row = checks.data_folder({"HARBOR_HOME": str(folder)})
    assert row.state == MISSING and row.needed and "not a folder" in row.text
    folder.unlink()
    folder.symlink_to(tmp_path / "gone")
    assert checks.data_folder({"HARBOR_HOME": str(folder)}).state == MISSING
    folder.unlink()
    folder.mkdir()
    monkeypatch.setattr(checks.os, "getuid", lambda: os.stat(folder).st_uid + 1)
    assert "another account" in checks.data_folder({"HARBOR_HOME": str(folder)}).text


def test_every_row_and_the_python_path_leave_the_home_folder_out(tmp_path, monkeypatch):
    environ = {"HOME": "/home/kim"}
    said = Row("Mail", "Files in /home/kim", LIMITED, "Cannot open /home/kim/Mail; /home/kimberly/Mail is fine.")
    monkeypatch.setattr(checks, "harbor", lambda *_: [said])
    monkeypatch.setattr(checks, "window", lambda *_: [])
    monkeypatch.setattr(checks, "features", lambda *_: [])
    row = checks.everything(None, environ)[0]
    assert (row.name, row.text) == ("Files in ~", "Cannot open ~/Mail; /home/kimberly/Mail is fine.")
    for home, text, want in (
            ("/home/kim", "you may not write to /home/kim.", "you may not write to ~."),
            ("/home/kim", "/home/kim/.moe is /home/kim/.", "~/.moe is ~/."),
            ("/home/kim", "/home/kim.old, /home/kim-2 and /home/kim2", "/home/kim.old, /home/kim-2 and /home/kim2"),
            ("//home//kim/", "/home/kim/x and //home//kim//x", "~/x and ~//x"),
            ("/", "/usr/bin", "/usr/bin")):
        assert checks.without_home(text, {"HOME": home}) == want
    monkeypatch.setattr(checks.sys, "executable", "/home/kim/python/bin/python3")
    assert checks.python_note(environ).startswith("~/python/bin/python3 (")
