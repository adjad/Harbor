"""find_files against the real file indexes: GNOME's LocalSearch (Tracker 3) and KDE's Baloo.

Each test gives the indexer a temporary home, starts it on a private bus, and waits for it to
have indexed three invented files before asking. A search that falls back to Harbor's own walk
adds a "Searched ..." sentence, so a test that sees none knows the index answered.
"""
from __future__ import annotations

import glob
import subprocess
from types import SimpleNamespace

import pytest

from service.linux.desktop import files
from tests.linux.harness import Child, need, wait_for

LEASE = "Tom's lease, 2026.txt"
DEPOSIT = "The security deposit is due in March."


@pytest.fixture
def profile(tmp_path, monkeypatch):
    """A home folder with Documents, and the environment an indexer started from here sees.
    Request it before session_bus: the bus, and what it starts, inherit this environment."""
    home = tmp_path / "home"
    for sub in (".config", ".cache", ".local/share", ".local/state"):
        (home / sub).mkdir(parents=True)
    run = tmp_path / "run"
    run.mkdir(mode=0o700)
    docs = home / "Documents"
    (docs / "Papers (old)").mkdir(parents=True)
    (docs / "Papers (old)" / LEASE).write_text(DEPOSIT)
    (docs / "Tom's lease, 2026 draft.txt").write_text("An unsigned draft.")
    (docs / "groceries.txt").write_text("milk and eggs")
    for name, value in {"HOME": home, "XDG_CONFIG_HOME": home / ".config",
                        "XDG_CACHE_HOME": home / ".cache", "XDG_DATA_HOME": home / ".local/share",
                        "XDG_STATE_HOME": home / ".local/state", "XDG_RUNTIME_DIR": run,
                        "GSETTINGS_BACKEND": "keyfile"}.items():
        monkeypatch.setenv(name, str(value))
    monkeypatch.setattr(files, "_known", {})
    return SimpleNamespace(home=home, docs=docs, papers=docs / "Papers (old)")


def program(name: str, *places: str) -> str:
    """A program that may live outside PATH (libexec)."""
    found = [p for place in places for p in glob.glob(place)]
    if found:
        return found[0]
    need(name)
    return name


def answered(profile) -> bool:
    """The index, not the walk, finds the lease by name and the deposit by content."""
    files._known.clear()
    named = files.find_files("lease")
    inside = files.find_files("security deposit", content=True)
    return ("Searched" not in named and LEASE in named
            and "Searched" not in inside and LEASE in inside)


def check(profile, backend: str) -> None:
    assert files.search_backend()[0] == backend
    shown = "~/Documents/Papers (old)/" + LEASE
    draft = "~/Documents/Tom's lease, 2026 draft.txt"

    by_name = files.find_files("lease")
    assert shown in by_name and draft in by_name and "Searched" not in by_name

    by_content = files.find_files("security deposit", content=True)
    assert shown in by_content and "groceries" not in by_content and "Searched" not in by_content

    by_kind = files.find_files("lease", kind="text")
    assert shown in by_kind and draft in by_kind and "Searched" not in by_kind

    inside = files.find_files("lease", folder=str(profile.papers))
    assert shown in inside and draft not in inside and "Searched" not in inside


def test_localsearch_finds_a_file_by_name_content_kind_and_folder(profile, session_bus, tmp_path, request):
    need("gsettings", "tracker3")
    miner = program("tracker-miner-fs-3", "/usr/libexec/tracker-miner-fs-3")
    extract = program("tracker-extract-3", "/usr/libexec/tracker-extract-3")
    schema = "org.freedesktop.Tracker3.Miner.Files"
    for key, value in (("index-recursive-directories", f"['{profile.docs}']"),
                       ("index-single-directories", "[]")):
        subprocess.run(["gsettings", "set", schema, key, value], check=True, timeout=20)
    for name, path in (("miner", miner), ("extract", extract)):
        child = Child([path] + (["--initial-sleep=0"] if name == "miner" else []),
                      log=tmp_path / f"{name}.log")
        request.addfinalizer(child.stop)
        if name == "miner":
            started = child
    wait_for(lambda: answered(profile), "LocalSearch indexing the test folder", started.process,
             started.log, timeout=120)
    check(profile, "localsearch")


def test_baloo_finds_a_file_by_name_content_kind_and_folder(profile, session_bus, tmp_path, request):
    need("balooctl", "baloosearch")
    indexer = program("baloo_file", "/usr/bin/baloo_file", "/usr/lib/*/libexec/baloo_file")
    (profile.home / ".config" / "baloofilerc").write_text("[Basic Settings]\nIndexing-Enabled=true\n")
    child = Child([indexer], log=tmp_path / "baloo.log")

    def stop():
        subprocess.run(["balooctl", "stop"], capture_output=True, timeout=15, check=False)
        child.stop()
    request.addfinalizer(stop)
    wait_for(lambda: answered(profile), "Baloo indexing the test folder", child.process, child.log,
             timeout=120)
    check(profile, "baloo")
