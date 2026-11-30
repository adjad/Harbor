"""restore_cache_backup.sh never falls back to a stale backup when an install is on record.

Runs both scripts against a throwaway HOME and a copied script folder with stub
fixtures (the same sandbox as test_rc3_cache_fixture_scripts.py), so nothing
here reads or writes the real ~/.moe.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
INSTALL = "install_cache_fixtures.sh"
RESTORE = "restore_cache_backup.sh"
MARKER = ".harbor_fixtures_installed"
FIXTURE_MESSAGES = "Synthetic Person | this is a fixture message\n"
STALE_MESSAGES = "Old Session | stale backup from an earlier test\n"
REAL_MESSAGES = "Sam Rivera | are we still on for Thursday?\n"
TOOLS = ("date", "dirname", "ls", "mkdir", "cp", "chmod", "cmp", "head", "rm")


class Sandbox:
    def __init__(self, tmp_path: Path) -> None:
        self.repo = tmp_path / "repo"
        self.home = tmp_path / "home"
        self.moe = self.home / ".moe"
        self.cache = self.moe / "cache"
        (self.repo / "scripts").mkdir(parents=True)
        for name in (INSTALL, RESTORE):
            shutil.copy(ROOT / "scripts" / name, self.repo / "scripts" / name)
        fixtures = self.repo / "test_fixtures" / "cache"
        fixtures.mkdir(parents=True)
        (fixtures / "messages.txt").write_text(FIXTURE_MESSAGES, encoding="utf-8")
        self.cache.mkdir(parents=True)

    def run(self, script: str, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(self.repo / "scripts" / script), *args],
            env={"HOME": str(self.home), "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
            capture_output=True, text=True, timeout=30,
        )

    def stale_backup(self) -> Path:
        stale = self.moe / "cache_backup_20200101_000000"
        stale.mkdir(parents=True)
        (stale / "messages.txt").write_text(STALE_MESSAGES, encoding="utf-8")
        return stale


@pytest.fixture
def box(tmp_path) -> Sandbox:
    for tool in TOOLS:
        probe = subprocess.run(["bash", "-c", f"{tool} </dev/null >/dev/null"],
                               capture_output=True, timeout=10)
        if b"Operation not permitted" in probe.stderr:
            pytest.skip(f"this sandbox does not allow executing {tool}")
    return Sandbox(tmp_path)


def test_empty_marker_removes_fixtures_and_ignores_an_older_backup(box) -> None:
    stale = box.stale_backup()
    timers = box.cache / "timers.json"
    timers.write_text("[]", encoding="utf-8")
    assert box.run(INSTALL).returncode == 0
    assert (box.cache / MARKER).read_text(encoding="utf-8").strip() == ""

    restored = box.run(RESTORE)

    assert restored.returncode == 1
    assert "no cache backup found" in restored.stderr
    assert not (box.cache / "messages.txt").exists()
    assert not (box.cache / MARKER).exists()
    assert timers.read_text(encoding="utf-8") == "[]"
    assert (stale / "messages.txt").read_text(encoding="utf-8") == STALE_MESSAGES


def test_empty_marker_keeps_a_file_resynced_since_install(box) -> None:
    assert box.run(INSTALL).returncode == 0
    (box.cache / "messages.txt").write_text(REAL_MESSAGES, encoding="utf-8")

    assert box.run(RESTORE).returncode == 1

    assert (box.cache / "messages.txt").read_text(encoding="utf-8") == REAL_MESSAGES


def test_missing_recorded_backup_refuses_instead_of_using_another(box) -> None:
    box.stale_backup()
    (box.cache / "messages.txt").write_text(FIXTURE_MESSAGES, encoding="utf-8")
    (box.cache / MARKER).write_text(str(box.moe / "cache_backup_gone") + "\n", encoding="utf-8")

    refused = box.run(RESTORE)

    assert refused.returncode == 1
    assert "is missing" in refused.stderr
    assert (box.cache / "messages.txt").read_text(encoding="utf-8") == FIXTURE_MESSAGES
    assert (box.cache / MARKER).exists()


def test_without_a_marker_the_newest_backup_is_still_used(box) -> None:
    box.stale_backup()
    (box.cache / "messages.txt").write_text(FIXTURE_MESSAGES, encoding="utf-8")

    restored = box.run(RESTORE)

    assert restored.returncode == 0, restored.stderr
    assert (box.cache / "messages.txt").read_text(encoding="utf-8") == STALE_MESSAGES
