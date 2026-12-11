"""The Trash, and the no-replace move that has to work where renameat2 doesn't."""
from __future__ import annotations

import errno
import os
import re
import types
from pathlib import Path
from urllib.parse import unquote_to_bytes

import pytest

from service import file_organization as fo
from service.linux.desktop import trash as trashmod
from service.linux.desktop.trash import trash


@pytest.fixture
def home(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "home"
    (root / ".config").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(root / ".config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(root / ".local" / "share"))
    return root


def info_of(home, name):
    return (home / ".local/share/Trash/info" / f"{name}.trashinfo").read_text("utf-8")


def test_a_file_goes_to_the_home_trash_with_its_info(home):
    (home / "Documents").mkdir()
    note = home / "Documents" / "plan a.txt"
    note.write_text("x")
    where = trash(note)
    assert where == home / ".local/share/Trash/files/plan a.txt"
    assert where.read_text() == "x" and not note.exists()
    lines = info_of(home, "plan a.txt").splitlines()
    assert lines[0] == "[Trash Info]"
    assert lines[1] == f"Path={home}/Documents/plan%20a.txt"
    assert re.fullmatch(r"DeletionDate=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", lines[2]) and len(lines) == 3


def test_a_name_that_is_taken_gets_another(home):
    for n in range(3):
        (home / "d").mkdir(exist_ok=True)
        (home / "d" / "a.txt").write_text(str(n))
        trash(home / "d" / "a.txt")
    files = sorted(p.name for p in (home / ".local/share/Trash/files").iterdir())
    assert files == ["a.2.txt", "a.3.txt", "a.txt"]
    assert sorted(p.name for p in (home / ".local/share/Trash/info").iterdir()) == [
        "a.2.txt.trashinfo", "a.3.txt.trashinfo", "a.txt.trashinfo"]
    assert (home / ".local/share/Trash/files/a.txt").read_text() == "0"


def test_a_leftover_with_no_info_is_not_overwritten(home):
    (home / ".local/share/Trash/files").mkdir(parents=True)
    (home / ".local/share/Trash/files/a.txt").write_text("old")
    (home / "a.txt").write_text("new")
    assert trash(home / "a.txt").name == "a.2.txt"
    assert (home / ".local/share/Trash/files/a.txt").read_text() == "old"


def test_odd_names_are_encoded_on_one_line(home):
    name = "tab\there\nline é #%.txt"
    (home / name).write_text("x")
    where = trash(home / name)
    text = info_of(home, name)
    assert len(text.splitlines()) == 3 and "%0A" in text and "%C3%A9" in text and "%25" in text
    path = text.splitlines()[1].removeprefix("Path=")
    assert os.fsdecode(unquote_to_bytes(path)) == f"{home}/{name}"
    assert where.exists()


def test_a_very_long_name_still_fits_with_its_info(home):
    name = "é" * 120 + ".txt"             # 244 bytes
    (home / name).write_text("x")
    where = trash(home / name)
    assert where.exists() and len(os.fsencode(where.name)) <= 200


def test_a_folder_moves_whole_and_a_link_moves_as_a_link(home):
    (home / "proj" / "sub").mkdir(parents=True)
    (home / "proj" / "sub" / "f").write_text("1")
    (home / "target.txt").write_text("keep")
    (home / "link").symlink_to(home / "target.txt")
    assert (trash(home / "proj") / "sub" / "f").read_text() == "1"
    kept = trash(home / "link")
    assert kept.is_symlink() and (home / "target.txt").read_text() == "keep"


def test_a_path_that_is_gone_is_none(home):
    assert trash(home / "never-was") is None


def test_the_big_things_are_refused(home, monkeypatch):
    (home / ".config" / "user-dirs.dirs").write_text('XDG_DOWNLOAD_DIR="$HOME/Herunterladen"\n')
    (home / "Herunterladen").mkdir()
    (home / "mnt").mkdir()
    (home / "note").write_text("x")
    (home / ".local/share/Trash/files").mkdir(parents=True)
    (home / ".local/share/Trash/files/old").write_text("x")
    monkeypatch.setattr(trashmod.os.path, "ismount", lambda p: str(p) == str(home / "mnt"))
    for refused, word in [("/", "home folder"), (home, "home folder"), (home.parent, "home folder"),
                          (home / "Herunterladen", "main folders"), (home / "mnt", "separate disk"),
                          (home / ".local/share/Trash", "already in the Trash"),
                          (home / ".local/share/Trash/files/old", "already in the Trash")]:
        with pytest.raises(OSError, match=word):
            trash(refused)
    assert (home / "Herunterladen").is_dir() and (home / "note").exists()


def test_a_failed_rename_leaves_the_file_and_no_info(home, monkeypatch):
    (home / "a.txt").write_text("x")

    def refuse(*args):
        raise PermissionError(errno.EACCES, "denied")
    monkeypatch.setattr(trashmod, "atomic_move_no_replace", refuse)
    with pytest.raises(OSError, match="a.txt was not moved to the Trash: Harbor isn't allowed"):
        trash(home / "a.txt")
    assert (home / "a.txt").read_text() == "x"
    assert list((home / ".local/share/Trash/info").iterdir()) == []


def test_losing_a_race_for_the_name_tries_the_next(home, monkeypatch):
    (home / "a.txt").write_text("x")
    real, calls = trashmod.atomic_move_no_replace, []

    def flaky(*args):
        calls.append(args[3])
        if len(calls) == 1:
            (home / ".local/share/Trash/files/a.txt").write_text("someone else's")
            raise FileExistsError(errno.EEXIST, "exists")
        return real(*args)
    monkeypatch.setattr(trashmod, "atomic_move_no_replace", flaky)
    assert trash(home / "a.txt").name == "a.2.txt"
    assert sorted(p.name for p in (home / ".local/share/Trash/info").iterdir()) == ["a.2.txt.trashinfo"]


def test_another_disk_uses_a_top_folder_trash_with_a_relative_path(tmp_path, home, monkeypatch):
    top = tmp_path.resolve() / "usb"
    (top / "pics").mkdir(parents=True)
    (top / "pics" / "x.png").write_text("x")
    uid = str(os.getuid())
    # no usable shared .Trash: the person's own .Trash-$uid
    assert trashmod._top_trash(top) == top / f".Trash-{uid}"
    monkeypatch.setattr(trashmod, "_trash_for", lambda item, dev: (trashmod._top_trash(top), top))
    where = trash(top / "pics" / "x.png")
    assert where == top / f".Trash-{uid}/files/x.png"
    assert (top / f".Trash-{uid}/info/x.png.trashinfo").read_text().splitlines()[1] == "Path=pics/x.png"


def test_the_shared_trash_needs_a_real_sticky_folder(tmp_path):
    uid = str(os.getuid())
    sticky = tmp_path / "a"
    (sticky / ".Trash").mkdir(parents=True)
    os.chmod(sticky / ".Trash", 0o1777)
    assert trashmod._top_trash(sticky) == sticky / ".Trash" / uid
    plain = tmp_path / "b"
    (plain / ".Trash").mkdir(parents=True)
    assert trashmod._top_trash(plain) == plain / f".Trash-{uid}"
    linked = tmp_path / "c"
    (linked / "elsewhere").mkdir(parents=True)
    os.chmod(linked / "elsewhere", 0o1777)
    (linked / ".Trash").symlink_to(linked / "elsewhere")
    assert trashmod._top_trash(linked) == linked / f".Trash-{uid}"


# -- the no-replace move where renameat2 can't -----------------------------------------

def fake_libc(monkeypatch, number=None):
    """Make renameat2 fail with `number` (or not exist) as the Linux branch sees it."""
    def renameat2(*args):
        return -1
    libc = types.SimpleNamespace() if number is None else types.SimpleNamespace(renameat2=renameat2)
    fake = types.SimpleNamespace(CDLL=lambda *a, **k: libc, c_int=int, c_char_p=bytes, c_uint=int,
                                 get_errno=lambda: number)
    monkeypatch.setattr(fo, "ctypes", fake)
    monkeypatch.setattr(fo, "sys", types.SimpleNamespace(platform="linux"))


@pytest.fixture
def pair(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "dst").mkdir()
    (tmp_path / "src" / "f").write_text("data")
    s = os.open(tmp_path / "src", os.O_RDONLY | os.O_DIRECTORY)
    d = os.open(tmp_path / "dst", os.O_RDONLY | os.O_DIRECTORY)
    yield tmp_path, s, d
    os.close(s)
    os.close(d)


@pytest.mark.parametrize("number", [errno.EINVAL, errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, None])
def test_link_and_unlink_stand_in_for_renameat2(monkeypatch, pair, number):
    tmp, s, d = pair
    inode = os.stat(tmp / "src" / "f").st_ino
    fake_libc(monkeypatch, number)
    fo.atomic_move_no_replace(s, "f", d, "g")
    assert not (tmp / "src" / "f").exists()
    assert (tmp / "dst" / "g").read_text() == "data" and os.stat(tmp / "dst" / "g").st_ino == inode


def test_the_fallback_never_replaces(monkeypatch, pair):
    tmp, s, d = pair
    (tmp / "dst" / "g").write_text("mine")
    fake_libc(monkeypatch, errno.ENOTSUP)
    with pytest.raises(FileExistsError):
        fo.atomic_move_no_replace(s, "f", d, "g")
    assert (tmp / "dst" / "g").read_text() == "mine" and (tmp / "src" / "f").exists()


def test_a_failed_unlink_takes_the_new_name_away(monkeypatch, pair):
    tmp, s, d = pair
    fake_libc(monkeypatch, errno.EINVAL)
    real = os.unlink

    def unlink(path, *, dir_fd=None):
        if dir_fd == s:
            raise PermissionError(errno.EACCES, "no")
        return real(path, dir_fd=dir_fd)
    monkeypatch.setattr(os, "unlink", unlink)
    with pytest.raises(OSError, match="move was undone"):
        fo.atomic_move_no_replace(s, "f", d, "g")
    assert (tmp / "src" / "f").read_text() == "data" and not (tmp / "dst" / "g").exists()


def test_no_links_either_is_a_plain_sentence(monkeypatch, pair):
    tmp, s, d = pair
    fake_libc(monkeypatch, errno.EINVAL)

    def link(*args, **kwargs):
        raise PermissionError(errno.EPERM, "no")
    monkeypatch.setattr(os, "link", link)
    with pytest.raises(OSError, match="can't move files without the risk of replacing") as raised:
        fo.atomic_move_no_replace(s, "f", d, "g")
    assert raised.value.errno == errno.ENOTSUP and (tmp / "src" / "f").exists()


def test_only_plain_files_use_the_fallback_and_other_errors_pass_through(monkeypatch, pair):
    tmp, s, d = pair
    (tmp / "src" / "sub").mkdir()
    (tmp / "src" / "ln").symlink_to("f")
    fake_libc(monkeypatch, errno.EINVAL)
    for name in ("sub", "ln"):
        with pytest.raises(OSError, match="only move plain files"):
            fo.atomic_move_no_replace(s, name, d, name)
    fake_libc(monkeypatch, errno.EXDEV)
    with pytest.raises(OSError) as raised:
        fo.atomic_move_no_replace(s, "f", d, "g")
    assert raised.value.errno == errno.EXDEV
    assert (tmp / "src" / "f").exists() and not Path(tmp / "dst" / "g").exists()


def test_a_folder_moved_into_itself_is_said_so(tmp_path):
    (tmp_path / "proj" / "sub").mkdir(parents=True)
    top = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    inner = os.open(tmp_path / "proj" / "sub", os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(OSError, match="can't be moved into itself"):
            fo._link_move(top, "proj", inner, "proj")
        with pytest.raises(OSError) as beside:              # elsewhere: the disk's own reason
            fo._link_move(top, "proj", top, "proj-again")
        assert "into itself" not in str(beside.value)
    finally:
        os.close(top)
        os.close(inner)
    assert (tmp_path / "proj" / "sub").is_dir() and not (tmp_path / "proj-again").exists()
