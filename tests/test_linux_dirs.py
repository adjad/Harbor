"""service/linux/dirs.py: the person's folders by their xdg-user-dirs names. Invented homes only."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from service.linux import dirs


@pytest.fixture
def home(tmp_path, monkeypatch):
    place = tmp_path / "home" / "ana"
    (place / ".config").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(place))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    return place


def config(home: Path, text: str, where: Path | None = None) -> None:
    target = (where or home / ".config") / "user-dirs.dirs"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


def test_no_file_means_the_english_folders(home):
    assert dirs.user_dir("downloads") == home / "Downloads"
    assert dirs.user_dir("public") == home / "Public"
    assert {n: dirs.user_dir(n).name for n in dirs._DIRS} == {
        "desktop": "Desktop", "documents": "Documents", "downloads": "Downloads",
        "pictures": "Pictures", "music": "Music", "videos": "Videos",
        "templates": "Templates", "public": "Public"}


def test_a_localised_folder_is_read(home):
    config(home, '# comment\nXDG_DOWNLOAD_DIR="$HOME/Téléchargements"\nXDG_PUBLICSHARE_DIR="$HOME/Partage"\n')
    assert dirs.user_dir("downloads") == home / "Téléchargements"
    assert dirs.user_dir("public") == home / "Partage"
    assert dirs.user_dir("music") == home / "Music"                # not listed: English


def test_an_absolute_value_and_shell_escapes(home):
    config(home, 'XDG_DESKTOP_DIR="/data/my \\"desk\\""\n'
                 'XDG_DOCUMENTS_DIR="$HOME/Docs \\$5 \\\\ more"\n')
    assert dirs.user_dir("desktop") == Path('/data/my "desk"')
    assert dirs.user_dir("documents") == home / "Docs $5 \\ more"


def test_home_itself_means_switched_off(home):
    config(home, 'XDG_DESKTOP_DIR="$HOME/"\nXDG_VIDEOS_DIR="$HOME"\nXDG_MUSIC_DIR="%s"\n' % home)
    assert dirs.user_dir("desktop") == home / "Desktop"
    assert dirs.user_dir("videos") == home / "Videos"
    assert dirs.user_dir("music") == home / "Music"


def test_a_later_line_wins_and_a_later_off_line_switches_it_off(home):
    config(home, 'XDG_PICTURES_DIR="$HOME/A"\nXDG_PICTURES_DIR="$HOME/B"\n'
                 'XDG_TEMPLATES_DIR="$HOME/T"\nXDG_TEMPLATES_DIR="$HOME"\n')
    assert dirs.user_dir("pictures") == home / "B"
    assert dirs.user_dir("templates") == home / "Templates"


@pytest.mark.parametrize("line", [
    'XDG_DOWNLOAD_DIR="$OTHER/x"',          # a variable that is not $HOME is never expanded
    'XDG_DOWNLOAD_DIR="$HOME/$(echo hi)"',  # nor a command
    'XDG_DOWNLOAD_DIR="`id`"',
    'XDG_DOWNLOAD_DIR="relative/path"',
    'XDG_DOWNLOAD_DIR=$HOME/NoQuotes',
    'XDG_DOWNLOAD_DIR="$HOME/unclosed',
    'XDG_UNKNOWN_DIR="/x"',
    'not a setting at all',
    '',
])
def test_unusable_lines_fall_back_to_english(home, line):
    config(home, line + "\n")
    assert dirs.user_dir("downloads") == home / "Downloads"


def test_a_file_that_is_binary_or_unreadable_is_ignored(home):
    (home / ".config" / "user-dirs.dirs").write_bytes(b"\xff\xfe\x00 XDG_DOWNLOAD_DIR=\x80")
    assert dirs.user_dir("downloads") == home / "Downloads"
    (home / ".config" / "user-dirs.dirs").unlink()
    (home / ".config" / "user-dirs.dirs").mkdir()                  # a directory where a file should be
    assert dirs.user_dir("downloads") == home / "Downloads"


def test_xdg_config_home_is_used_when_absolute_and_ignored_when_not(home, tmp_path, monkeypatch):
    elsewhere = tmp_path / "cfg"
    config(home, 'XDG_DOWNLOAD_DIR="$HOME/Home-config"\n')
    config(home, 'XDG_DOWNLOAD_DIR="$HOME/Elsewhere"\n', elsewhere)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(elsewhere))
    assert dirs.user_dir("downloads") == home / "Elsewhere"
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative/cfg")
    assert dirs.user_dir("downloads") == home / "Home-config"
    monkeypatch.setenv("XDG_CONFIG_HOME", "")
    assert dirs.user_dir("downloads") == home / "Home-config"


def test_an_unknown_name_is_an_error(home):
    with pytest.raises(ValueError):
        dirs.user_dir("trash")


def test_no_shell_is_ever_run(home, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("ran a program")
    for owner, name in ((subprocess, "run"), (subprocess, "Popen"), (os, "system"), (os, "popen")):
        monkeypatch.setattr(owner, name, refuse)
    config(home, 'XDG_DOWNLOAD_DIR="$HOME/$(touch /tmp/x)"\nXDG_MUSIC_DIR="$HOME/Musique"\n')
    assert dirs.user_dir("downloads") == home / "Downloads"
    assert dirs.user_dir("music") == home / "Musique"
    dirs.resolve("~/Downloads/x")


# -- resolve ------------------------------------------------------------------------

@pytest.fixture
def french(home):
    config(home, 'XDG_DOWNLOAD_DIR="$HOME/Téléchargements"\nXDG_DOCUMENTS_DIR="$HOME/Documents"\n')
    return home


def test_the_english_name_goes_to_the_localised_folder_when_only_that_exists(french):
    (french / "Téléchargements").mkdir()
    assert dirs.resolve("~/Downloads/a/b.txt") == french / "Téléchargements" / "a" / "b.txt"
    assert dirs.resolve("~/Downloads") == french / "Téléchargements"


def test_the_literal_folder_wins_when_it_exists(french):
    (french / "Téléchargements").mkdir()
    (french / "Downloads").mkdir()
    assert dirs.resolve("~/Downloads/x") == french / "Downloads" / "x"


def test_a_file_is_not_a_folder(french):
    (french / "Téléchargements").mkdir()
    (french / "Downloads").write_text("a file named like the folder")
    assert dirs.resolve("~/Downloads/x") == french / "Téléchargements" / "x"


def test_neither_folder_there_keeps_the_literal_path(french):
    assert dirs.resolve("~/Downloads/x") == french / "Downloads" / "x"


def test_a_configured_folder_equal_to_the_english_one_changes_nothing(french):
    assert dirs.resolve("~/Documents/x") == french / "Documents" / "x"


def test_other_paths_are_only_expanded(french):
    assert dirs.resolve("~") == french
    assert dirs.resolve("~/Projects/x") == french / "Projects" / "x"
    assert dirs.resolve("~/DownloadsOld/x") == french / "DownloadsOld" / "x"
    assert dirs.resolve("/var/tmp/x") == Path("/var/tmp/x")
    assert dirs.resolve("notes/x") == Path("notes/x")
    assert dirs.resolve("") == Path("")


def test_each_english_name_maps_to_its_own_setting(home):
    config(home, "".join(f'XDG_{key}_DIR="$HOME/L{english}"\n' for key, english in dirs._DIRS.values()))
    for name, (_, english) in dirs._DIRS.items():
        (home / f"L{english}").mkdir()
        assert dirs.resolve(f"~/{english}/f") == home / f"L{english}" / "f", name


def test_a_tools_path_arguments_go_to_the_localised_folder(french):
    from service.tools.registry import REGISTRY
    import service.tools  # noqa: F401 - registers every built-in tool
    (french / "Téléchargements").mkdir()
    given = {"source": "~/Downloads/a.txt", "destination": "~/Desktop-notes/a.txt"}
    assert dirs.in_args("move_path", given) == {
        "source": str(dirs.user_dir("downloads") / "a.txt"), "destination": "~/Desktop-notes/a.txt"}
    assert given["source"] == "~/Downloads/a.txt"                # the model's own call is not changed
    for tool, names in dirs._PATH_ARGS.items():
        assert set(names) <= set(REGISTRY[tool].parameters["properties"]), tool


@pytest.mark.parametrize("typed", ["~/Downloads/Invoices/", "~/Downloads/Invoices", "~/Downloads/", "~/Downloads",
                                   "~/Downloads//etc/Invoices/"])
def test_a_folder_stays_a_folder_for_the_real_move_and_its_always_allow(french, typed):
    """A "/" at the end is the only thing that says "into this folder" while it isn't there yet.
    Without it the file would be renamed to "Invoices", and "Always allow" would cover its parent."""
    from service.safety import grants
    from service.tools.builtin import move_path
    real = french / "Téléchargements"
    real.mkdir()
    (french / "a.txt").write_text("invented")
    args = {"source": "~/a.txt", "destination": typed}
    wanted = real / typed.removeprefix("~/Downloads").strip("/")
    into = typed.endswith("/") or wanted.is_dir()
    given = dirs.in_args("move_path", args)
    assert given["destination"] == str(real) + typed.removeprefix("~/Downloads")
    assert move_path(**given).startswith("moved ")
    assert (wanted / "a.txt" if into else wanted).read_text() == "invented" and not (french / "a.txt").exists()
    assert not (french / "Downloads").exists()
    if typed.endswith("/"):                         # the same folder as the call itself named
        assert dirs.resolve(grants.scope_for("move_path", args)) == wanted
    assert Path(grants.scope_for("move_path", given)) == (wanted if into else wanted.parent)


def test_a_spoken_file_goes_into_the_folder_that_was_named(french):
    (french / "Téléchargements").mkdir()
    assert dirs.in_args("text_to_speech", {"text": "Hi", "save_to": "~/Downloads/Spoken/"})["save_to"] == (
        str(french / "Téléchargements") + "/Spoken/")


@pytest.mark.parametrize("name", ["Téléchargements", "Mes [vieux] fichiers*"])
def test_a_pattern_moves_with_its_folder(home, name):
    """organize_files takes "~/Downloads/*.txt" only when it names the same folder as `folder`."""
    from service.file_organization import build_plan
    config(home, f'XDG_DOWNLOAD_DIR="$HOME/{name}"\n')
    (home / name).mkdir()
    (home / name / "a.txt").write_text("invented")
    (home / name / "b.pdf").write_text("invented")
    for pattern in ("~/Downloads/*.txt", "*.txt"):
        given = dirs.in_args("organize_files", {
            "pattern": pattern, "folder": "~/Downloads", "destination": "~/Downloads/Texts"})
        plan = build_plan(given["pattern"], given["folder"], given["destination"])
        assert [move.source for move in plan.moves] == [str((home / name).resolve() / "a.txt")], pattern
        assert plan.destination == str((home / name).resolve() / "Texts")


@pytest.mark.parametrize("tool, args", [
    ("create_note", {"folder": "~/Downloads"}), ("list_dir", {"path": "/etc"}), ("list_dir", {"path": 3}),
    ("list_dir", {}), ("list_dir", "not arguments"), ("run_shell", {"cmd": "ls ~/Downloads"})])
def test_other_arguments_are_left_alone(french, tool, args):
    assert dirs.in_args(tool, args) is args


def test_the_safety_check_gets_the_real_path():
    # The rewrite sits between reading the call and everything that judges or runs it.
    source = (Path(__file__).resolve().parents[1] / "service" / "agent" / "loop.py").read_text()
    body = source[source.index("for call_index, tc in enumerate(tool_calls):"):]
    assert body.index("_dirs.in_args(name, args)") < body.index("_validate_args(tool, args)")
    assert body.index("_dirs.in_args(name, args)") < body.index("execute_tool(")
