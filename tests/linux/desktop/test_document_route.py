"""The route that turns a file the front window shows into text for Search."""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

from service import documents
from service.linux.features import document


@pytest.fixture(autouse=True)
def _proc(monkeypatch):
    """/proc is Linux's. A Mac answers the same question through fcntl."""
    if sys.platform != "linux":
        import fcntl
        monkeypatch.setattr(document, "_opened", lambda handle: os.fsdecode(
            fcntl.fcntl(handle, fcntl.F_GETPATH, b"\0" * 1024).rstrip(b"\0")))


@pytest.fixture
def read(monkeypatch):
    """Ask for a path; the document reader is replaced by one that records what reached it."""
    seen = []

    async def extract(name, data, *, large=False, **_):
        seen.append((name, data, large))
        return data.decode(), False
    monkeypatch.setattr(documents, "extract_async", extract)

    def ask(path):
        return asyncio.run(document.read_shown(document.Shown(path=str(path))))
    ask.seen = seen
    return ask


def test_the_shown_file_is_read_whole(read, tmp_path):
    file = tmp_path / "café $(id).pdf"
    file.write_bytes(b"lease ends in May")
    assert read(file) == {"ok": True, "text": "lease ends in May", "title": file.name, "partial": False}
    assert read.seen == [(file.name, b"lease ends in May", True)]


def test_only_an_ordinary_file_is_opened(read, tmp_path):
    pipe = tmp_path / "pipe.pdf"
    os.mkfifo(pipe)                                     # opening it normally would wait for ever
    for path in (tmp_path, pipe, tmp_path / "gone.pdf", "relative.pdf", "/tmp/a\0b"):
        answer = read(path)
        assert answer["ok"] is False and answer["error"].endswith(".")
        assert str(tmp_path) not in answer["error"]
    assert not read.seen


def test_private_folders_are_refused_even_through_a_link(read, tmp_path):
    private = Path.home() / ".ssh" / "id_test"
    link = tmp_path / "notes.txt"
    link.symlink_to(private)
    for path in (private, link):
        assert read(path) == {"ok": False, "error": document._PRIVATE}
    assert not read.seen


def test_the_systems_own_files_are_refused_even_through_a_link(read, tmp_path):
    for target in ("/proc/self/environ", "/proc/1/cmdline", "/sys/class/net", "/dev/zero", "/dev/../dev/null"):
        link = tmp_path / f"report-{len(os.listdir(tmp_path))}.pdf"
        link.symlink_to(target)
        for path in (target, link):
            assert read(path) == {"ok": False, "error": document._SYSTEM}, path
    assert not read.seen


def test_a_system_file_seen_only_once_opened_is_refused(read, tmp_path, monkeypatch):
    file = tmp_path / "notes.txt"
    file.write_text("invented")
    monkeypatch.setattr(document, "_opened", lambda handle: "/proc/self/environ")
    assert read(file) == {"ok": False, "error": document._SYSTEM}
    assert not read.seen


def test_harbors_own_files_and_other_hidden_ones_are_refused(read, tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    link = tmp_path / "report.txt"
    for name in (".moe/chats.json", ".config/some-app/data.txt"):
        file = home / name
        file.parent.mkdir(parents=True)
        file.write_bytes(b"private")
        link.unlink(missing_ok=True)
        link.symlink_to(file)
        for path in (file, link):
            assert read(path) == {"ok": False, "error": document._PRIVATE}
    assert not read.seen


def test_a_moved_harbor_folder_is_still_harbors(read, tmp_path, monkeypatch):
    folder = tmp_path / "harbor data"
    folder.mkdir()
    (folder / "notes.txt").write_bytes(b"private")
    monkeypatch.setenv("HARBOR_HOME", str(folder))
    assert read(folder / "notes.txt") == {"ok": False, "error": document._PRIVATE}
    (tmp_path / "harbor data 2.txt").write_bytes(b"mine")
    assert read(tmp_path / "harbor data 2.txt")["text"] == "mine"


@pytest.mark.parametrize("hidden", [".moe", "Elsewhere"])
def test_a_folder_swapped_for_a_link_after_the_check_is_refused(read, tmp_path, monkeypatch, hidden):
    home = (tmp_path / "home").resolve()
    monkeypatch.setenv("HOME", str(home))
    shown, other = home / "Papers", home / hidden
    for folder in (shown, other):
        folder.mkdir(parents=True)
        (folder / "a.txt").write_bytes(folder.name.encode())
    real_open = os.open

    def swap_then_open(path, *args, **kwargs):
        if str(path) == str(shown / "a.txt"):
            shown.rename(home / "Moved")
            shown.symlink_to(other)
        return real_open(path, *args, **kwargs)
    monkeypatch.setattr(os, "open", swap_then_open)
    answer = read(shown / "a.txt")
    assert answer == {"ok": False, "error": document._PRIVATE if hidden == ".moe" else document._MISSING}
    assert shown.is_symlink() and not read.seen


def test_a_file_that_is_too_big_is_refused(read, tmp_path, monkeypatch):
    monkeypatch.setattr(documents, "MAX_DOCUMENT_BYTES", 10)
    file = tmp_path / "big.txt"
    file.write_bytes(b"x" * 11)
    assert "too big" in read(file)["error"] and not read.seen


def test_what_the_reader_says_reaches_the_person(tmp_path, monkeypatch):
    file = tmp_path / "scan.pdf"
    file.write_bytes(b"%PDF")

    async def extract(*_, **__):
        raise ValueError("That document has no text Harbor can read.")
    monkeypatch.setattr(documents, "extract_async", extract)
    answer = asyncio.run(document.read_shown(document.Shown(path=str(file))))
    assert answer == {"ok": False, "error": "That document has no text Harbor can read."}


def test_the_route_is_offered():
    assert [(r.path, r.methods) for router in document.routers() for r in router.routes] == [
        ("/desktop/document", {"POST"})]
