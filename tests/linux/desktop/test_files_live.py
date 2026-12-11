"""find_files against the real file indexes: GNOME's LocalSearch (Tracker 3) and KDE's Baloo.

Each test gives the indexer a temporary home, starts it on a private bus, and waits for it to
have indexed three invented files before asking. A search that falls back to Harbor's own walk
adds a "Searched ..." sentence, so a test that sees none knows the index answered.
"""
from __future__ import annotations

import glob
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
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
    need("dbus-daemon")                     # before a folder is made outside the test's own
    # Not below /tmp: indexers leave that out. A folder of its own in the real home instead.
    base = Path(tempfile.mkdtemp(prefix="harbor-index-", dir=Path.home()))
    home = base / "home"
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
    yield SimpleNamespace(home=home, docs=docs, papers=docs / "Papers (old)")
    shutil.rmtree(base, ignore_errors=True)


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


def wait_until_answered(profile, what: str, child: Child, *questions: list[str]) -> None:
    """Wait for the index; when it never answers, show what Harbor and the index each said."""
    try:
        wait_for(lambda: answered(profile), what, child.process, child.log, timeout=90)
    except RuntimeError as error:
        files._known.clear()
        told = [f"backend: {files.search_backend()}", f"name: {files.find_files('lease')}",
                f"content: {files.find_files('security deposit', content=True)}"]
        for argv in questions:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=20, check=False)
            told.append(f"$ {' '.join(argv)}\n[{done.returncode}] {done.stdout[-1500:]}{done.stderr[-1500:]}")
        raise AssertionError("\n".join([str(error), *told])) from None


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
                      log=tmp_path / f"{name}.log", env={**os.environ, "G_MESSAGES_DEBUG": "all"})
        request.addfinalizer(child.stop)
        if name == "miner":
            started = child
    ask = ["tracker3", "sparql", "--dbus-service=org.freedesktop.Tracker3.Miner.Files", "--query"]
    wait_until_answered(
        profile, "LocalSearch indexing the test folder", started,
        ["gsettings", "list-recursively", schema], ["tracker3", "daemon"],
        [*ask, "SELECT ?f ?n { ?f a nfo:FileDataObject ; nfo:fileName ?n }"],
        [*ask, "SELECT ?ie ?f { ?ie nie:isStoredAs ?f }"],
        [*ask, "SELECT ?ie ?t { ?ie nie:plainTextContent ?t }"],
        ["tail", "-n", "40", str(tmp_path / "extract.log")])
    check(profile, "localsearch")


def test_baloo_finds_a_file_by_name_content_kind_and_folder(profile, session_bus, tmp_path, request,
                                                            monkeypatch):
    need("balooctl", "baloosearch")
    indexer = program("baloo_file", "/usr/bin/baloo_file", "/usr/lib/*/libexec/baloo_file")
    (profile.home / ".config" / "baloofilerc").write_text("[Basic Settings]\nIndexing-Enabled=true\n")
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")      # its extractor is a program with a screen
    child = Child([indexer], log=tmp_path / "baloo.log")

    def stop():
        subprocess.run(["balooctl", "stop"], capture_output=True, timeout=15, check=False)
        child.stop()
    request.addfinalizer(stop)
    wait_until_answered(profile, "Baloo indexing the test folder", child,
                        ["balooctl", "status"], ["baloosearch", "lease"], ["baloosearch", "deposit"])
    check(profile, "baloo")
