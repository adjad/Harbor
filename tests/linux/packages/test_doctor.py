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
        "mail": "raise RuntimeError('broken area')\n",
        "quiet": 'AREA = "quiet"\n',
        "cold": 'known = "missing"\ndef probe():\n    global known\n    known = "ok"\n'
                'def doctor():\n    return [("Looked", known, "Looked first.")]\n',
        "text": 'AREA = "text"\ndef doctor():\n    return [("One", "missing", "A bare name.", "grim")]\n'})
    rows = checks.features(layout, {"PATH": "/usr/bin"})
    assert Row("System", "Clipboard", LIMITED, "Copy works only inside Harbor.", ("wl-copy",)) in rows
    assert Row("System", "Volume", OK, "Works.") in rows
    assert Row("Text", "One", MISSING, "A bare name.", ("grim",)) in rows
    assert [row.group for row in rows if "stopped early" in row.text] == ["Mail"]
    assert Row("Cold", "Looked", OK, "Looked first.") in rows
    assert len(rows) == 5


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


def _runtime(tmp_path):
    folder = tmp_path / "run"
    folder.mkdir(mode=0o700)
    return folder


@pytest.mark.parametrize("before", [None, 0o775])
def test_running_doctor_first_leaves_a_data_folder_harbor_accepts(tmp_path, before):
    """Under Ubuntu's umask 002 the folder used to be open to its group, and Harbor then refused to start."""
    home = tmp_path / "home"
    if before:
        home.mkdir()
        home.chmod(before)
    run = subprocess.run(
        [sys.executable, "-c", "import os, runpy; os.umask(0o002); runpy.run_module('harbor_doctor', run_name='__main__')"],
        # Its own HOME and runtime folder: without them it would make folders in the real home.
        env={"HARBOR_HOME": str(home), "HOME": str(tmp_path / "user"), "XDG_RUNTIME_DIR": str(_runtime(tmp_path)), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
             "PYTHONPATH": f"{ROOT / 'linux'}{os.pathsep}{ROOT / 'linux' / 'doctor'}"},
        capture_output=True, text=True, timeout=120)
    assert "Private folder" in run.stdout, run.stderr
    assert home.stat().st_mode & 0o077 == 0
