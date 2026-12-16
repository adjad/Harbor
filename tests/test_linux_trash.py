"""The freedesktop Trash writer: layout, names, other filesystems, refusals."""
from __future__ import annotations

import errno
import os
import re
import stat
from urllib.parse import unquote

import pytest

from service.providers.notes import trash


@pytest.fixture
def world(tmp_path, monkeypatch):
    home = tmp_path / "home"
    work = home / "Notes"
    work.mkdir(parents=True)
    xdg = tmp_path / "xdg"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg))
    return type("W", (), {"tmp": tmp_path, "work": work, "trash": xdg / "Trash"})


def _info(world, stored):
    return (world.trash / "info" / (stored + ".trashinfo")).read_text()


def test_home_layout_and_trashinfo(world):
    f = world.work / "Plan A.md"
    f.write_text("hello")
    got = trash.trash(f)
    assert not f.exists()
    assert (world.trash / "files" / got.stored_name).read_text() == "hello"
    info = _info(world, got.stored_name)
    lines = info.splitlines()
    assert lines[0] == "[Trash Info]"
    assert lines[1] == "Path=" + str(os.path.realpath(f)).replace(" ", "%20")
    assert re.fullmatch(r"DeletionDate=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", lines[2])
    assert stat.S_IMODE(os.stat(world.trash).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(world.trash / "info").st_mode) == 0o700
    assert stat.S_IMODE(os.stat(world.trash / "info" / (got.stored_name + ".trashinfo")).st_mode) == 0o600


def test_path_is_percent_encoded_for_unicode_and_newlines(world):
    f = world.work / "caf\u00e9 \u7b14\u8bb0\n100%.md"
    f.write_text("x")
    got = trash.trash(f)
    path_line = _info(world, got.stored_name).splitlines()[1]
    assert "\n" not in path_line and "%0A" in path_line and "%25" in path_line
    assert unquote(path_line[len("Path="):]) == str(os.path.realpath(f))


def test_name_collisions_get_a_number_and_info_is_exclusive(world):
    names = []
    for _ in range(3):
        f = world.work / "same.md"
        f.write_text("x")
        names.append(trash.trash(f).stored_name)
    assert names == ["same.md", "same 2.md", "same 3.md"]
    # An info file somebody else already made holds its name.
    (world.trash / "info" / "other.md.trashinfo").write_text("[Trash Info]\n")
    f = world.work / "other.md"
    f.write_text("x")
    assert trash.trash(f).stored_name == "other 2.md"
    assert (world.trash / "info" / "other.md.trashinfo").read_text() == "[Trash Info]\n"


def test_a_leftover_in_files_is_never_replaced(world):
    (world.trash / "files").mkdir(parents=True)
    (world.trash / "files" / "x.md").write_text("old")
    f = world.work / "x.md"
    f.write_text("new")
    got = trash.trash(f)
    assert got.stored_name == "x 2.md"
    assert (world.trash / "files" / "x.md").read_text() == "old"


def test_never_unlinks_or_copies(world, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("unlink or copy used")
    f = world.work / "n.md"
    f.write_text("x")
    monkeypatch.setattr(os, "remove", boom)
    monkeypatch.setattr(os, "unlink", boom)
    import shutil
    monkeypatch.setattr(shutil, "copy2", boom)
    monkeypatch.setattr(shutil, "copyfile", boom)
    trash.trash(f)


def test_folder_and_link_are_trashed_as_themselves(world):
    d = world.work / "dir"
    d.mkdir()
    (d / "in.md").write_text("x")
    secret = world.tmp / "secret.txt"
    secret.write_text("keep")
    link = world.work / "ln"
    link.symlink_to(secret)
    trash.trash(d)
    trash.trash(link)
    assert secret.read_text() == "keep"
    assert (world.trash / "files" / "dir" / "in.md").exists()
    assert (world.trash / "files" / "ln").is_symlink()


def test_other_filesystem_uses_topdir_trash_with_relative_path(world, monkeypatch):
    top = world.tmp / "mnt"
    (top / "sub").mkdir(parents=True)
    f = top / "sub" / "a b.md"
    f.write_text("x")
    monkeypatch.setattr(trash, "_dev", lambda p: -1)           # home trash is elsewhere
    monkeypatch.setattr(trash, "_topdir", lambda p: str(top))
    got = trash.trash(f)
    uid = os.getuid()
    assert got.trash_dir == str(top / f".Trash-{uid}")
    assert _topinfo(got).splitlines()[1] == "Path=sub/a%20b.md"
    assert stat.S_IMODE(os.stat(got.trash_dir).st_mode) == 0o700


def _topinfo(got):
    with open(got.info_path) as fh:
        return fh.read()


def test_shared_dot_trash_only_when_sticky_and_not_a_link(world, monkeypatch):
    top = world.tmp / "mnt"
    top.mkdir()
    monkeypatch.setattr(trash, "_dev", lambda p: -1)
    monkeypatch.setattr(trash, "_topdir", lambda p: str(top))
    uid = os.getuid()

    shared = top / ".Trash"
    shared.mkdir()
    os.chmod(shared, 0o1777)
    f = top / "a.md"
    f.write_text("x")
    assert trash.trash(f).trash_dir == str(shared / str(uid))

    os.chmod(shared, 0o777)                                   # not sticky
    g = top / "b.md"
    g.write_text("x")
    assert trash.trash(g).trash_dir == str(top / f".Trash-{uid}")

    os.chmod(shared, 0o1777)                                  # sticky, but a link
    shared.rmdir() if not any(shared.iterdir()) else None
    elsewhere = world.tmp / "elsewhere"
    elsewhere.mkdir()
    os.chmod(elsewhere, 0o1777)
    if shared.exists():
        import shutil
        shutil.rmtree(shared)
    shared.symlink_to(elsewhere)
    h = top / "c.md"
    h.write_text("x")
    assert trash.trash(h).trash_dir == str(top / f".Trash-{uid}")
    assert not any(elsewhere.iterdir())


def test_no_usable_trash_refuses_and_leaves_the_file(world, monkeypatch):
    f = world.work / "keep.md"
    f.write_text("x")
    (world.tmp / "xdg").write_text("a file where the data dir should be")
    top = world.tmp / "mnt"
    top.mkdir()
    os.chmod(top, 0o500)
    monkeypatch.setattr(trash, "_topdir", lambda p: str(top))
    try:
        with pytest.raises(trash.TrashRefused):
            trash.trash(f)
    finally:
        os.chmod(top, 0o700)
    assert f.read_text() == "x"


def test_cross_device_rename_is_refused_not_copied(world, monkeypatch):
    f = world.work / "x.md"
    f.write_text("x")
    real = os.rename

    def exdev(*a, **k):
        raise OSError(errno.EXDEV, "cross-device")
    monkeypatch.setattr(os, "rename", exdev)
    with pytest.raises(trash.TrashRefused):
        trash.trash(f)
    monkeypatch.setattr(os, "rename", real)
    assert f.read_text() == "x"
    assert not list((world.trash / "info").glob("*"))          # the reserved name was released


def test_relative_and_missing_paths_are_refused(world):
    with pytest.raises(trash.TrashRefused):
        trash.trash("relative.md")
    with pytest.raises(trash.TrashRefused):
        trash.trash(world.work / "nope.md")
