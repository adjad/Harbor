"""The person's folders under their own language's names."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from service.linux.desktop import folders


@pytest.fixture
def home(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "home"
    (root / ".config").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(root / ".config"))
    return root


def write(home, text):
    path = home / ".config" / "user-dirs.dirs"
    path.write_text(text, "utf-8")
    return path


GERMAN = '''# This file is written by xdg-user-dirs-update
XDG_DESKTOP_DIR="$HOME/Schreibtisch"
XDG_DOWNLOAD_DIR="$HOME/Downloads"
XDG_TEMPLATES_DIR="$HOME/Vorlagen"
XDG_PUBLICSHARE_DIR="$HOME/Öffentlich"
XDG_DOCUMENTS_DIR="$HOME/Dokumente"
XDG_MUSIC_DIR="$HOME/Musik"
XDG_PICTURES_DIR="$HOME/Bilder"
XDG_VIDEOS_DIR="$HOME/Videos"
'''


def test_german_names_are_read(home):
    write(home, GERMAN)
    found = folders.user_folders()
    assert found["documents"] == home / "Dokumente"
    assert found["pictures"] == home / "Bilder"
    assert found["public"] == home / "Öffentlich"
    assert len(found) == 8


def test_hostile_and_odd_lines_are_ignored_not_run(home, tmp_path):
    marker = tmp_path / "ran"
    write(home, f'''XDG_DESKTOP_DIR="$(touch {marker})"
XDG_DOWNLOAD_DIR="`touch {marker}`"
XDG_MUSIC_DIR="$OTHER/Music"
XDG_PICTURES_DIR="Pictures"
XDG_VIDEOS_DIR=$HOME/Videos
XDG_PUBLICSHARE_DIR="$HOME/a\\"b\\$c" # trailing comment
XDG_TEMPLATES_DIR="/srv/\\\\tpl"
XDG_DOCUMENTS_DIR="$HOMEWORK/x"
XDG_BOGUS_DIR="/etc"
not a line
''')
    found = folders.user_folders()
    assert not marker.exists()
    assert found == {"public": home / 'a"b$c', "templates": Path("/srv/\\tpl")}


def test_a_folder_pointing_at_home_is_turned_off(home):
    (home / "Downloads").mkdir()
    write(home, 'XDG_DOWNLOAD_DIR="$HOME"\nXDG_DESKTOP_DIR="${HOME}/"\n')
    found = folders.user_folders()
    assert "downloads" not in found and "desktop" not in found
    assert folders.folder("Downloads") is None


def test_english_names_are_the_default_only_where_they_exist(home):
    (home / "Documents").mkdir()
    assert folders.user_folders() == {"documents": home / "Documents"}
    write(home, 'XDG_MUSIC_DIR="$HOME/Musik"\n')
    assert folders.user_folders() == {"documents": home / "Documents", "music": home / "Musik"}


def test_the_file_is_read_again_when_it_changes(home):
    path = write(home, 'XDG_MUSIC_DIR="$HOME/Musik"\n')
    assert folders.user_folders()["music"] == home / "Musik"
    path.write_text('XDG_MUSIC_DIR="$HOME/Musique"\n')
    os.utime(path, ns=(1, 2))
    assert folders.user_folders()["music"] == home / "Musique"


def test_folder_takes_english_names_and_paths(home):
    write(home, GERMAN)
    for given in ("Documents", "documents", "~/Documents", "~/documents/", "Document"):
        assert folders.folder(given) == home / "Dokumente"
    assert folders.folder("Movies") == home / "Videos"
    assert folders.folder("Nonsense") is None


def test_localized_swaps_only_a_missing_english_folder(home):
    write(home, GERMAN)
    (home / "Dokumente").mkdir()
    (home / "Bilder").mkdir()
    assert folders.localized("~/Documents/x.txt") == f"{home}/Dokumente/x.txt"
    assert folders.localized(f"{home}/Documents") == f"{home}/Dokumente"
    assert folders.localized("~/Documents/a/b") == f"{home}/Dokumente/a/b"
    # unchanged: another path, the real folder missing, the English one existing
    assert folders.localized("/tmp/Documents") == "/tmp/Documents"
    assert folders.localized("~/Music") == "~/Music"
    assert folders.localized(".") == "."
    (home / "Pictures").mkdir()
    assert folders.localized("~/Pictures/x") == "~/Pictures/x"
    assert folders.localized("~/Dokumente/x") == "~/Dokumente/x"


# -- the arguments Harbor moves to these folders before the safety check -------------------------
# service/linux/dirs.py (the foundation part) does that. These two are skipped until its table of
# path arguments is here, and then fail until it has "open_app": ("target",).

@pytest.fixture
def dirs():
    from service.linux import dirs as found
    if not hasattr(found, "_PATH_ARGS"):
        pytest.skip("service/linux/dirs.py doesn't move path arguments yet")
    return found


def test_a_file_to_open_is_looked_for_in_the_localised_folder(home, dirs):
    write(home, GERMAN)
    (home / "Dokumente").mkdir()
    (home / "Dokumente" / "a.pdf").write_text("x")

    def moved(target):
        return dirs.in_args("open_app", {"name": "Documents", "target": target})
    assert moved("~/Documents/a.pdf") == {"name": "Documents", "target": str(home / "Dokumente" / "a.pdf")}
    for target in ("https://example.org/~/Documents/a.pdf", "~/Projects/a.pdf", "Documents", "", None):
        assert moved(target) == {"name": "Documents", "target": target}


def test_every_path_argument_of_these_tools_is_moved(dirs):
    import service.tools  # noqa: F401 - registers every built-in tool
    from service.linux.features import files, screen, system
    from service.tools.registry import REGISTRY
    paths = {"path", "folder", "source", "destination", "target", "file"}
    for tool in {**system.TOOLS, **files.TOOLS, **screen.TOOLS}.keys() & REGISTRY.keys():
        takes = paths & REGISTRY[tool].parameters["properties"].keys()
        assert takes <= set(dirs._PATH_ARGS.get(tool, ())), tool
