"""File reads keep the boundary a read-only `cat` keeps (2026-11 security review).

read_file, list_dir and search_files are fs_read. They used to be allowed for every
path that was not one of a few credential roots, so injected text could have Harbor
read the engine's API key, ~/.npmrc or shell history with no card. Now:

* the wider set of key files asks in every mode (view-only refuses), grant or not;
* any other hidden file or folder in home, and ~/Library, asks outside full access,
  the same places _read_only_shell_path refuses for `cat` and `ls`;
* ordinary documents, iCloud Drive and folders outside home are still read unasked.

Pure policy checks: no file is read.
"""
from pathlib import Path

import pytest

from service.safety import grants, policy


@pytest.fixture
def mode(monkeypatch):
    def set_mode(name):
        monkeypatch.setattr(policy, "_FULL_ACCESS", name == "full")
        monkeypatch.setattr(policy, "_READ_ONLY", name == "view")
        monkeypatch.setattr(policy, "_KEEP_FLOOR", True)
    monkeypatch.setattr(grants, "check", lambda *args: None)
    set_mode("default")
    return set_mode


def read(path, tool="read_file"):
    key = "folder" if tool == "search_files" else "path"
    return policy.decide("fs_read", {key: path, "query": "x"}, tool=tool).tier


_KEYS = ["~/.npmrc", "~/.pypirc", "~/.git-credentials", "~/.docker/config.json", "~/.kube/config",
         "~/.bash_history", "~/.zsh_history", "~/.claude.json", "~/.claude/settings.json",
         "~/.omlx/settings.json", "~/.config/git/credentials", "~/.moe/engine/base/settings.json",
         "~/.moe/facts.db", "~/.moe/mail_memory/store.db-wal"]


@pytest.mark.parametrize("path", _KEYS)
def test_key_files_ask_in_every_mode(path, mode, monkeypatch):
    for name in ("default", "full"):
        mode(name)
        assert read(path) is policy.Tier.CONFIRM, (name, path)
    monkeypatch.setattr(grants, "check", lambda *args: "allow")
    assert read(path) is policy.Tier.CONFIRM
    mode("view")
    assert read(path) is policy.Tier.DENY


def test_harbor_databases_ask_under_harbor_home(mode):
    from service.paths import MOE_DIR
    mode("full")
    for name in ("sessions.db", "behavior.db-shm", "mail_memory/x.sqlite"):
        assert read(str(MOE_DIR / name)) is policy.Tier.CONFIRM, name
    assert read(str(MOE_DIR / "engine" / "base" / "settings.json")) is policy.Tier.CONFIRM
    assert read(str(MOE_DIR / "notes.txt")) is policy.Tier.ALLOW


@pytest.mark.parametrize("path,tool", [
    ("~/.config/some-app/token", "read_file"), ("~/.env", "read_file"),
    ("~/code/project/.env", "read_file"), ("~/.moe", "list_dir"), ("~/.local", "list_dir"),
    ("~/Library/Application Support/Some App/state.json", "read_file"),
    ("~/Library/Mail", "list_dir"), ("~/library/messages/chat.db", "read_file"),
    ("~/Library/Mobile Documents", "list_dir"), ("~/Library", "search_files"),
    ("~/Documents/../.npmrc-ish", "read_file"),
])
def test_hidden_and_library_paths_ask_outside_full_access(path, tool, mode):
    assert read(path, tool) is policy.Tier.CONFIRM
    mode("view")
    assert read(path, tool) is policy.Tier.DENY
    mode("full")
    assert read(path, tool) is policy.Tier.ALLOW


def test_a_visible_link_to_a_hidden_file_asks(mode, tmp_path):
    hidden = Path.home() / ".zprofile"
    link = tmp_path / "innocent.txt"
    link.symlink_to(hidden)
    assert read(str(link)) is policy.Tier.CONFIRM


@pytest.mark.parametrize("path,tool", [
    ("~/Documents/report.pdf", "read_file"), ("~/Desktop/notes.txt", "read_file"),
    ("~/Downloads/invoice.docx", "read_file"), ("~/Downloads", "list_dir"),
    ("~/code/project/README.md", "read_file"), ("~", "list_dir"), ("~/Documents", "search_files"),
    ("~/Library/Mobile Documents/com~apple~CloudDocs/Lease.pdf", "read_file"),
    ("~/Library/CloudStorage/Dropbox/plan.txt", "read_file"),
    ("/Volumes/Backup/photos/list.txt", "read_file"),
])
def test_ordinary_documents_are_still_read_unasked(path, tool, mode):
    for name in ("default", "view", "full"):
        mode(name)
        assert read(path, tool) is policy.Tier.ALLOW, (name, path)


def test_ordinary_tmp_files_and_pathless_reads_are_unchanged(mode, tmp_path):
    target = tmp_path / "notes.txt"
    assert read(str(target)) is policy.Tier.ALLOW
    assert policy.decide("fs_read", {"query": "pointers"}, tool="study_slides").tier is policy.Tier.ALLOW


@pytest.mark.parametrize("cmd", ["cat ~/.npmrc", "head ~/.zsh_history", "cat ~/.docker/config.json",
                                 "cat ~/.omlx/settings.json", "cat ~/.moe/engine/base/settings.json"])
def test_shell_reads_of_the_new_key_files_ask_with_full_access(cmd, mode):
    mode("full")
    assert policy.decide("shell", {"cmd": cmd}, tool="run_shell").tier is policy.Tier.CONFIRM
