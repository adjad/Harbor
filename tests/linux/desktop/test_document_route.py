"""The route that turns a file the front window shows into text for Search."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from service import documents
from service.linux.features import document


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
