"""Saving a person's notes to a file they picked."""
from __future__ import annotations

import os
import stat

import pytest

import tests.linux.pages.fakes  # noqa: F401 - puts harbor_shell on the path
from harbor_shell.logic import saving


def test_names_keep_the_title_and_drop_what_a_file_name_cannot_hold():
    assert saving.file_name("Bike lanes: do they help?", "Research") == "Bike lanes do they help.md"
    assert saving.file_name("日本語", "Research") == "日本語.md"
    assert saving.file_name("../../etc", "Research") == "etc.md"
    assert saving.file_name(" / ", "Research") == "Research.md"
    assert len(saving.file_name("a" * 300, "Research")) == 83


def test_the_file_is_private_whatever_the_umask_and_replaces_a_link_not_its_target(tmp_path):
    kept = tmp_path / "kept.txt"
    kept.write_text("mine")
    link = tmp_path / "notes.md"
    link.symlink_to(kept)
    before = os.umask(0)
    try:
        saving.save_text(str(link), "words")
    finally:
        os.umask(before)
    assert link.read_text() == "words" and not link.is_symlink() and kept.read_text() == "mine"
    assert stat.S_IMODE(link.stat().st_mode) == 0o600


def test_a_failed_save_leaves_the_earlier_file_and_nothing_else(tmp_path, monkeypatch):
    target = tmp_path / "notes.md"
    target.write_text("before")
    def full(*_args):
        raise OSError("disk full")
    monkeypatch.setattr(saving.os, "fsync", full)
    with pytest.raises(OSError):
        saving.save_text(str(target), "after")
    assert target.read_text() == "before" and [p.name for p in tmp_path.iterdir()] == ["notes.md"]
