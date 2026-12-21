"""/resetharbor's service side (service/harbor_reset.py).

Everything runs on a scratch home under pytest's temp dir: a fake user home with
a fake ~/.moe seeded with every kind of Harbor state plus model files. Nothing
touches the real ~/.moe, Google, the Keychain, TCC or a live service.
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from service import harbor_reset as R

REAL_ERASE = R.erase_home
REAL_LIVE = R._service_live

# Every kind of state Harbor keeps in its home, as top-level names.
DELETED = {
    # caches: mail, messages, notes, calendar/reminders sync, contacts, brief
    "cache",
    # chats and sessions, memories and facts, research, Today's store
    "sessions.db", "sessions.db-wal", "sessions.db-shm", "facts.db", "facts.db-wal",
    "assistant.db", "assistant.db-wal", "assistant.db-shm",
    "research.db", "research.db-wal", "research.db-shm", "research_cache", "knowledge",
    # learned behavior and routines
    "behavior.db", "behavior.db-wal", "behavior.db-shm", "behavior_runtime.db",
    # About you, check-ins, brief state, daily workspace, attention, proactive
    "profile.json", "profile.json.bad-20261026", "checkins.json", "brief_state.json",
    "daily-workspace", "attention", "proactive",
    # outbox receipts, audit log, diagnostics, debug exports, corpus runs
    "assistant-delivery-receipts.json", "audit.jsonl", "diagnostics", "debug-exports",
    # the reminder ledger, its set-aside copy, and a temp file a crash left behind
    "reminder-action-ledger.json", "reminder-action-ledger.damaged.json",
    # the person's hours and the copy kept in case that file is damaged
    "user_hours.json", "user_hours.last-good.json",
    ".reminder-action-ledger.json.0000.tmp",
    "corpus-runs", "corpus-prompts.json",
    # Google: tokens, workspace-mcp credentials and its uv install
    "gmail.json", "google_workspace", "uv",
    # permission grants, user MCP servers, skills
    "grants.json", "mcp.json", "skills",
    # everything else Harbor writes, and whatever a later version adds
    "backend-runtime.json", "codex_monitor_state.json", "node-inbox.db", "phone-gateway",
    "something-a-later-version-adds.json",
    # links: removed as links, their targets untouched
    "linked-out", "linked-dir",
}
KEPT = {"engine", "config.yaml", "provisioning", ".credential-generation", ".helper-transaction.json",
        "omlx-runtime-authorization.json", ".provisioning.lock", ".config.lock", ".engine-mode.lock"}
# With the encrypted vault on, ~/.moe is the vault volume's root: its marker and the
# volume's own housekeeping (HarborVault.volumeHousekeeping) stay, the housekeeping
# folders emptied (R.VOLUME_HOUSEKEEPING).
VAULT_KEPT = {".harbor-vault", ".metadata_never_index", ".fseventsd", ".Spotlight-V100", ".Trashes",
              ".TemporaryItems", ".DocumentRevisions-V100"}
MODEL = "engine/models/Jundot/gemma-4-E4B-it-oQ4e-mtp/model.safetensors"
CONFIG = {
    "engine": {"mode": "bundled", "port": 8791},
    "installed_models": ["gemma-4-E4B-it-oQ4e-mtp"],
    "roles": {"general": "gemma-4-E4B-it-oQ4e-mtp", "agent": "gemma-4-E4B-it-oQ4e-mtp"},
    "inference": {
        "bindings": {
            "general": {"endpoint": "local", "model_id": "gemma-4-E4B-it-oQ4e-mtp"},
            "reasoning": {"endpoint": "cloud", "model_id": "frontier-model"},
        },
        "endpoints": {"cloud": {"enabled": True, "base_url": "https://api.example.invalid"}},
    },
    "remote_parity": True,
    "daily_summary_times": {"morning": 7, "evening": 21},
    "behavior": {"enabled": True},
    "proactive_auto_add": True,
}


def _write(path: Path, text: str = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture(autouse=True)
def no_live_service(monkeypatch):
    """Never probe the real service port from a test: no service is running."""
    monkeypatch.setattr(R, "_service_live", lambda port=8765: False)


def _marker(home, **fields):
    """Write a marker the way the route does, with any fields changed."""
    doc = {**R.new_marker(), **fields}
    R.write_marker(home, doc)
    return doc


@pytest.fixture
def world(tmp_path):
    user = tmp_path / "user"
    home = user / ".moe"
    outside = tmp_path / "outside"
    _write(outside / "precious.txt", "not Harbor's")
    _write(outside / "dir" / "inner.txt", "not Harbor's either")
    for name in DELETED - {"linked-out", "linked-dir"}:
        if "." in name and not name.startswith("cache"):
            _write(home / name)
        else:
            _write(home / name / "item.json")
    _write(home / "cache" / "mail_gists.json")
    _write(home / "cache" / "messages.txt")
    _write(home / "cache" / "notes.txt")
    (home / "cache" / "escape").symlink_to(outside / "precious.txt")
    (home / "diagnostics" / "escape-dir").symlink_to(outside / "dir", target_is_directory=True)
    (home / "linked-out").symlink_to(outside / "precious.txt")
    (home / "linked-dir").symlink_to(outside / "dir", target_is_directory=True)
    _write(home / MODEL, "weights")
    _write(home / "engine" / "base" / "settings.json", "{}")
    _write(home / "engine" / "base" / "model_settings.json", "{}")
    _write(home / "engine" / "home" / "state.json", "{}")
    _write(home / "engine" / "memory_guard.json", "{}")
    _write(home / "engine" / "engine.log", "request text")
    _write(home / "engine" / "engine.log.1", "older request text")
    _write(home / "engine" / "base" / "cache" / "kv-0001.safetensors", "prompt cache")
    _write(home / "engine" / "base" / "logs" / "server.log", "request text")
    _write(home / "provisioning" / "endpoints.json", "{}")
    for name in (".credential-generation", ".helper-transaction.json", "omlx-runtime-authorization.json",
                 ".provisioning.lock", ".config.lock", ".engine-mode.lock"):
        _write(home / name, "")
    (home / "config.yaml").write_text(yaml.safe_dump(CONFIG))
    return {"user": user, "home": home, "outside": outside}


def test_a_move_lock_left_in_the_home_is_removed_and_listed(world):
    """The lock files a reset's own archive erase takes are not listed (above); one a
    storage move left before the reset is an ordinary leftover: removed and listed."""
    home, user = world["home"], world["user"]
    (home / ".consolidate.lock").write_bytes(b"")
    result = R.erase_home(home, user)
    assert result["failed"] == []
    assert set(result["removed"]) == DELETED | {".consolidate.lock", "engine/engine.log",
                                                 "engine/engine.log.1"}
    assert {p.name for p in home.iterdir()} == KEPT


def test_reset_removes_exactly_the_delete_list_and_keeps_the_model(world):
    home, user = world["home"], world["user"]
    assert {p.name for p in home.iterdir()} == DELETED | KEPT
    result = R.erase_home(home, user)
    assert result["failed"] == []
    assert set(result["removed"]) == DELETED | {"engine/engine.log", "engine/engine.log.1"}
    assert set(result["kept"]) == KEPT
    assert {p.name for p in home.iterdir()} == KEPT
    assert R.leftover_entries(home) == []
    # The model, the engine's settings and key, and its credential plumbing survive.
    assert (home / MODEL).read_text() == "weights"
    for kept in ("engine/base/settings.json", "engine/base/model_settings.json", "engine/home/state.json",
                 "engine/memory_guard.json", "provisioning/endpoints.json",
                 # The running engine's prompt cache waits for the stopped engine (resume_pending).
                 "engine/base/cache/kv-0001.safetensors", "engine/base/logs/server.log"):
        assert (home / kept).exists(), kept
    assert not (home / "engine" / "engine.log").exists()
    assert not (home / "engine" / "engine.log.1").exists(), "the set-aside log holds request text too"
    # Links were removed as links; what they pointed at outside is untouched.
    assert (world["outside"] / "precious.txt").read_text() == "not Harbor's"
    assert (world["outside"] / "dir" / "inner.txt").read_text() == "not Harbor's either"


def test_config_keeps_only_the_engine_and_model_choice(world):
    R.erase_home(world["home"], world["user"])
    assert yaml.safe_load((world["home"] / "config.yaml").read_text()) == {
        "engine": {"mode": "bundled"},
        "installed_models": ["gemma-4-E4B-it-oQ4e-mtp"],
        "roles": {"general": "gemma-4-E4B-it-oQ4e-mtp", "agent": "gemma-4-E4B-it-oQ4e-mtp"},
        "inference": {"bindings": {"general": {"endpoint": "local", "model_id": "gemma-4-E4B-it-oQ4e-mtp"}}},
    }
    assert (world["home"] / "config.yaml").stat().st_mode & 0o077 == 0


def test_the_keep_list_is_explicit():
    assert R.KEEP_ENTRIES == frozenset(KEPT | VAULT_KEPT | {R.MARKER, R.APP_DONE})
    assert R.MARKER == ".reset-pending" and R.APP_DONE == ".reset-pending.app" and R.MAX_ATTEMPTS == 3
    assert R.ENGINE_DELETE == frozenset({"engine.log", "engine.log.1"})
    assert R.ENGINE_CACHES == ("base/cache", "base/logs")
    assert R.trimmed_config(None) == {} and R.trimmed_config(["x"]) == {}


def test_the_housekeeping_emptied_is_the_volumes_own_as_the_app_lists_it():
    """Kept as folders, emptied: every name the app counts as the volume's own
    housekeeping except the vault's marker and Spotlight's off switch, kept as they are."""
    swift = (Path(__file__).resolve().parents[1] / "app/Sources/HarborApp/HarborVault.swift").read_text()
    listed = swift.split("static let volumeHousekeeping: Set<String> = [", 1)[1].split("]", 1)[0]
    names = {part.strip().strip('"') for part in listed.replace("\n", " ").split(",") if part.strip()}
    assert names == {"marker", ".metadata_never_index"} | set(R.VOLUME_HOUSEKEEPING)
    assert set(R.VOLUME_HOUSEKEEPING) == VAULT_KEPT - {".harbor-vault", ".metadata_never_index"}
    # One folder per user inside the Trash and the saves in progress; macOS's own settings kept.
    assert R.VOLUME_HOUSEKEEPING[".Trashes"] == (True, frozenset())
    assert R.VOLUME_HOUSEKEEPING[".TemporaryItems"] == (True, frozenset())
    assert R.VOLUME_HOUSEKEEPING[".DocumentRevisions-V100"] == (False, frozenset())
    assert R.VOLUME_HOUSEKEEPING[".Spotlight-V100"] == (False, frozenset({"VolumeConfiguration.plist"}))
    assert R.VOLUME_HOUSEKEEPING[".fseventsd"] == (False, frozenset({"no_log"}))


def _housekeeping(home: Path, outside: Path) -> None:
    """macOS's own folders at the root of a volume, holding copies and traces of
    what Harbor wrote."""
    me = str(os.getuid())
    _write(home / ".Trashes" / me / "old-chat.json", "a chat moved to the Trash")
    _write(home / ".Trashes" / me / "old-folder" / "notes.txt", "notes moved to the Trash")
    (home / ".Trashes" / me / "escape").symlink_to(outside / "precious.txt")
    (home / ".Trashes" / "linked-user").symlink_to(outside / "dir", target_is_directory=True)
    _write(home / ".TemporaryItems" / f"folders.{me}" / "TemporaryItems" / "save.tmp", "a save in progress")
    _write(home / ".DocumentRevisions-V100" / "db-V1" / "db.sqlite", "earlier versions")
    _write(home / ".Spotlight-V100" / "VolumeConfiguration.plist", "indexing off")
    _write(home / ".Spotlight-V100" / "Store-V2" / "A1B2C3" / "store.db", "indexed text")
    _write(home / ".fseventsd" / "fseventsd-uuid", "")
    _write(home / ".fseventsd" / "0000000000a1b2c3", "changed paths")
    _write(home / ".fseventsd" / "no_log", "")


@pytest.mark.parametrize("vault_on", [True, False])
def test_reset_keeps_the_vaults_marker_and_empties_the_volumes_own_folders(world, request, vault_on):
    """With the vault on, ~/.moe is the vault's volume: without its marker the app
    can't open the vault again and the service won't start, and Spotlight's off switch
    stays too. macOS's own folders stay, but emptied: each can hold a copy or a trace of
    what Harbor wrote (the Trash, saves in progress, earlier versions, the index, the
    log of changed paths). With the vault off, such a folder is treated the same way."""
    from service import vault
    if vault_on:
        request.getfixturevalue("vault_models_outside")
    home, user, outside = world["home"], world["user"], world["outside"]
    me = str(os.getuid())
    _write(home / vault.MARKER, "")
    _write(home / ".metadata_never_index", "")
    _housekeeping(home, outside)
    result = R.erase_home(home, user, trash_id="c0ffee12")
    assert (home / vault.MARKER).is_file()
    assert (home / ".metadata_never_index").is_file(), "Spotlight stays off for the volume"
    assert os.listdir(home / ".Trashes") == [me] and os.listdir(home / ".Trashes" / me) == []
    assert os.listdir(home / ".TemporaryItems") == [f"folders.{me}"]
    assert os.listdir(home / ".TemporaryItems" / f"folders.{me}") == []
    assert os.listdir(home / ".DocumentRevisions-V100") == []
    assert os.listdir(home / ".Spotlight-V100") == ["VolumeConfiguration.plist"]
    assert os.listdir(home / ".fseventsd") == ["no_log"]
    assert (outside / "precious.txt").read_text() == "not Harbor's"
    assert (outside / "dir" / "inner.txt").exists(), "links are removed as links, never followed"
    assert {f".Trashes/{me}/old-chat.json", f".Trashes/{me}/escape", ".Trashes/linked-user",
            ".fseventsd/0000000000a1b2c3", ".Spotlight-V100/Store-V2"} <= set(result["removed"])
    assert result["emptied"] == sorted(R.VOLUME_HOUSEKEEPING)
    assert {vault.MARKER, ".metadata_never_index", ".fseventsd", ".Trashes"} <= set(result["kept"])
    assert not (home / "sessions.db").exists()
    assert result["failed"] == [] and result["stuck"] == [] and result["trashed"] == []
    assert R.leftover_entries(home) == []


def test_housekeeping_that_cant_be_emptied_is_said_and_never_moved(world, monkeypatch):
    """macOS's own files, which this account can't delete or even list, stay where they
    are: never renamed to the trash (a later pass retries only Harbor's own names), and
    each one is said, by the route's pass and by the restart pass."""
    home, user = world["home"], world["user"]
    me = str(os.getuid())
    _housekeeping(home, world["outside"])
    _write(home / ".Trashes" / "0" / "trashed-by-root.txt")
    real_remove = R._remove

    def remove(path, device=None):
        if path.name == "old-chat.json":
            raise PermissionError("held")
        real_remove(path, device)

    monkeypatch.setattr(R, "_remove", remove)
    unreadable = [home / ".fseventsd", home / ".Trashes" / "0"]
    for folder in unreadable:
        folder.chmod(0o000)
    try:
        result = R.erase_home(home, user, trash_id="c0ffee12")
        assert result["trashed"] == []
        assert result["stuck"] == sorted([f".Trashes/{me}/old-chat.json", ".Trashes/0/", ".fseventsd/"])
        assert R.cant_delete_lines(result["failed"]) == [
            f"Couldn't delete: .Trashes/{me}/old-chat.json",
            "Couldn't empty macOS's own folders: .Trashes/0, .fseventsd"]
        assert ".Spotlight-V100" in result["emptied"] and ".fseventsd" not in result["emptied"]
        _marker(home, phase="first-pass")
        doc = R.resume_pending(home, user)
    finally:
        for folder in unreadable:
            folder.chmod(0o700)
    assert (home / ".Trashes" / me / "old-chat.json").exists()
    assert (home / ".fseventsd" / "0000000000a1b2c3").exists()
    assert doc["phase"] == "erased" and doc["pending"] == []
    assert f"Couldn't delete: .Trashes/{me}/old-chat.json" in doc["problems"]
    assert "Couldn't empty macOS's own folders: .Trashes/0, .fseventsd" in doc["problems"]


def test_the_persons_own_trash_is_emptied_where_the_trash_folder_cant_be_listed(world):
    """macOS makes .Trashes writable but not readable, so each account reaches only its
    own folder in it: that one is emptied, and nothing else is claimed or said."""
    home, user = world["home"], world["user"]
    me = str(os.getuid())
    _write(home / ".Trashes" / me / "old-chat.json", "a chat moved to the Trash")
    (home / ".Trashes").chmod(0o333)
    try:
        result = R.erase_home(home, user)
    finally:
        (home / ".Trashes").chmod(0o700)
    assert os.listdir(home / ".Trashes") == [me] and os.listdir(home / ".Trashes" / me) == []
    assert result["failed"] == [] and result["emptied"] == [".Trashes"]


def test_macos_own_folders_this_account_cant_list_are_out_of_reach_not_a_failure(world, monkeypatch):
    """With the vault attached with owners on, macOS is expected to keep .fseventsd,
    .Spotlight-V100 and .DocumentRevisions-V100 as root's, mode 700 (not yet checked on a
    real vault): this account can't list them, let alone empty them, and with the vault on
    what they hold stays encrypted in it. The person can't act on that, so it never makes
    a reset say it couldn't finish (the route's "erased", the restart pass's problems). A
    folder of the person's own that can't be listed, and anything of its own that can't be
    deleted, is still said (the test above)."""
    home, user = world["home"], world["user"]
    _housekeeping(home, world["outside"])
    macos = {home / ".fseventsd", home / ".Spotlight-V100", home / ".DocumentRevisions-V100"}
    owned_by_another = getattr(R, "_owned_by_another", None)
    # Folders owned by root can't be made here: these stand in for them.
    monkeypatch.setattr(R, "_owned_by_another", lambda path: path in macos, raising=False)
    for folder in macos:
        folder.chmod(0o000)
    try:
        result = R.erase_home(home, user, trash_id="c0ffee12")
        _marker(home, phase="first-pass")
        doc = R.resume_pending(home, user)
    finally:
        for folder in macos:
            folder.chmod(0o700)
    assert result["failed"] == [] and result["stuck"] == [] and result["trashed"] == []
    assert result.get("unreachable") == [".DocumentRevisions-V100/", ".Spotlight-V100/", ".fseventsd/"]
    assert result["emptied"] == [".TemporaryItems", ".Trashes"], "never called emptied"
    assert (home / ".fseventsd" / "0000000000a1b2c3").exists(), "never reached"
    assert doc["phase"] == "erased" and doc["problems"] == []
    assert owned_by_another is not None
    assert os.getuid() == 0 or owned_by_another(Path("/")), "root's"
    assert not owned_by_another(home / ".fseventsd"), "this account's own"


def test_macos_own_entries_this_account_cant_delete_from_a_folder_it_can_list_are_out_of_reach(world, monkeypatch):
    """A folder of macOS's that this account can list (mode 755, say) but whose entries are
    another account's (root's): deleting them is refused, and nothing the person could do in
    Harbor would reach them, so the folder is out of reach as if it couldn't be listed, never
    a failure. An entry of this account's own that can't be deleted is still said."""
    home, user = world["home"], world["user"]
    _housekeeping(home, world["outside"])
    events, store = home / ".fseventsd", home / ".Spotlight-V100" / "Store-V2"
    macos = {events / "0000000000a1b2c3", store}
    # Entries owned by root can't be made here: these stand in for them, in folders this
    # account can list but not change.
    monkeypatch.setattr(R, "_owned_by_another", lambda path: path in macos)
    held = [events, store / "A1B2C3"]
    for folder in held:
        folder.chmod(0o555)
    try:
        result = R.erase_home(home, user, trash_id="c0ffee12")
        _marker(home, phase="first-pass")
        doc = R.resume_pending(home, user)
    finally:
        for folder in held:
            folder.chmod(0o700)
    assert result["unreachable"] == [".Spotlight-V100/", ".fseventsd/"]
    assert result["failed"] == result["stuck"] == [".fseventsd/fseventsd-uuid"], "this account's own is said"
    assert result["trashed"] == []
    assert (events / "0000000000a1b2c3").exists() and (store / "A1B2C3" / "store.db").exists()
    assert ".fseventsd" not in result["emptied"] and ".Spotlight-V100" not in result["emptied"]
    assert doc["phase"] == "erased" and doc["problems"] == ["Couldn't delete: .fseventsd/fseventsd-uuid"]


@pytest.mark.parametrize("record", [
    *({"state": "migrating", "step": step} for step in
      ("start", "key", "image", "engine-moving", "engine", "staged", "mounted", "copied", "rolling-back")),
    {"state": "an-unknown-state"}, {"state": "active", "schema_version": 2}, "not a record",
])
def test_reset_never_runs_while_the_vault_is_moving_or_its_record_is_unknown(world, monkeypatch, record):
    """Reset finds the engine's folder outside only from an active record
    (_engine_roots, vault.outside_engine_dir). In every other state the service, and so
    Reset's route and its restart pass, never starts: service/main.py checks the vault
    before it runs the reset."""
    from service import vault
    monkeypatch.delenv("HARBOR_HOME", raising=False)
    home, user = world["home"], world["user"]
    doc = record if isinstance(record, str) else json.dumps({"schema_version": 1, "mountpoint": str(home), **record})
    _write(vault.state_path(user), doc)
    assert vault.locked_reason(user) is not None
    assert vault.outside_engine_dir(user) is None and vault.plain_copy_left(user) is None


def test_a_plain_copy_left_from_turning_the_vault_on_is_said(world, vault_models_outside):
    """The app erases the plain copy at every launch, before the service starts; one
    still there at the restart pass couldn't be erased. A reset never reaches outside
    ~/.moe, so it says so instead of claiming nothing of Harbor's is left in plain text."""
    from service import vault
    home, user = world["home"], world["user"]
    plain = user / ".moe-vault-migrating"
    _write(plain / "sessions.db", "chats from before the vault")
    record = json.loads(vault.state_path(user).read_text())
    vault.state_path(user).write_text(json.dumps({**record, "erase_pending": True}))
    assert vault.plain_copy_left(user) == plain
    _marker(home, phase="first-pass")
    doc = R.resume_pending(home, user)
    assert doc["phase"] == "erased" and doc["problems"] == [R.PLAIN_COPY_LEFT]
    assert (plain / "sessions.db").exists()
    assert "~/.moe-vault-migrating" in R.PLAIN_COPY_LEFT


def test_a_plain_copy_left_from_an_undone_turn_off_is_said_by_its_own_name(world, vault_models_outside):
    """A turn-off undone part way leaves ~/.moe-vault-returning beside the vault, not
    ~/.moe-vault-migrating: the restart pass names the folder it found."""
    from service import vault
    home, user = world["home"], world["user"]
    plain = user / ".moe-vault-returning"
    _write(plain / "sessions.db", "chats copied out of the vault")
    assert vault.plain_copy_left(user) == plain
    _marker(home, phase="first-pass")
    doc = R.resume_pending(home, user)
    assert doc["phase"] == "erased" and doc["problems"] == [R.PLAIN_COPY_RETURNING_LEFT]
    assert "~/.moe-vault-returning" in R.PLAIN_COPY_RETURNING_LEFT
    assert "~/.moe-vault-migrating" not in R.PLAIN_COPY_RETURNING_LEFT


def _kept_from_an_older_harbor(user: Path) -> Path:
    kept = user / "Library" / "Application Support" / "Harbor" / "engine" / "kept-from-an-older-harbor"
    _write(kept / "2026-01-02-030405" / "base" / "settings.json", '{"api_key": "invented-old-key"}')
    _write(kept / "2026-01-02-030405" / "home" / "state.json", "{}")
    return kept


@pytest.mark.parametrize("vault_on", [True, False])
def test_reset_erases_what_the_vault_kept_from_an_older_harbor(world, monkeypatch, vault_on, request):
    """What an older Harbor wrote outside the vault and the vault kept aside (vault.KEPT)
    holds that build's engine settings and key: a reset deletes it, with the vault on
    (it is in the engine folder outside) and after the vault was turned off (it stays
    there). The models beside it are never touched."""
    home, user = world["home"], world["user"]
    if vault_on:
        request.getfixturevalue("vault_models_outside")
    else:
        monkeypatch.delenv("HARBOR_HOME", raising=False)
    kept = _kept_from_an_older_harbor(user)
    _write(kept.parent / "models" / "Jundot" / "invented-model" / "model.safetensors", "weights")
    result = R.erase_home(home, user)
    assert not kept.exists()
    assert R.KEPT_SHOWN in result["removed"] and R.KEPT_SHOWN not in result["failed"]
    assert (kept.parent / "models" / "Jundot" / "invented-model" / "model.safetensors").read_text() == "weights"


def test_kept_from_an_older_harbor_that_cant_be_deleted_is_said_never_trashed(world, vault_models_outside):
    home, user = world["home"], world["user"]
    kept = _kept_from_an_older_harbor(user)
    held = kept / "2026-01-02-030405" / "base"
    held.chmod(0o500)
    try:
        result = R.erase_home(home, user, trash_id="c0ffee12")
    finally:
        held.chmod(0o700)
    assert (kept / "2026-01-02-030405" / "base" / "settings.json").exists()
    assert R.KEPT_SHOWN in result["failed"] and R.KEPT_SHOWN in result["stuck"]
    assert not any("kept-from" in t for t in result["trashed"]), "never moved to the trash"
    assert [n for n in kept.parent.iterdir() if n.name.startswith(R.TRASH_PREFIX)] == []
    assert any(R.KEPT_SHOWN in line for line in R.cant_delete_lines(result["stuck"]))


def test_a_kept_folder_reached_through_a_link_is_never_followed(world, monkeypatch, tmp_path):
    monkeypatch.delenv("HARBOR_HOME", raising=False)
    home, user = world["home"], world["user"]
    elsewhere = tmp_path / "elsewhere"
    _write(elsewhere / "kept-from-an-older-harbor" / "keep-me.txt", "not Harbor's")
    support = user / "Library" / "Application Support" / "Harbor"
    support.mkdir(parents=True)
    (support / "engine").symlink_to(elsewhere, target_is_directory=True)
    result = R.erase_home(home, user)
    assert (elsewhere / "kept-from-an-older-harbor" / "keep-me.txt").read_text() == "not Harbor's"
    assert R.KEPT_SHOWN not in result["removed"]


def test_without_the_vault_a_folder_of_that_name_is_never_called_a_plain_copy(world, monkeypatch):
    from service import vault
    monkeypatch.delenv("HARBOR_HOME", raising=False)
    home, user = world["home"], world["user"]
    _write(user / ".moe-vault-migrating" / "sessions.db")
    assert vault.read_state(user) is None and vault.plain_copy_left(user) is None
    _marker(home, phase="first-pass")
    assert R.PLAIN_COPY_LEFT not in R.resume_pending(home, user)["problems"]


def test_a_linked_config_is_dropped_not_followed(world):
    home = world["home"]
    (home / "config.yaml").unlink()
    (home / "config.yaml").symlink_to(world["outside"] / "precious.txt")
    R.erase_home(home, world["user"])
    assert not (home / "config.yaml").exists() and not (home / "config.yaml").is_symlink()
    assert (world["outside"] / "precious.txt").read_text() == "not Harbor's"


def test_a_database_waits_for_its_write_ahead_log(world, monkeypatch):
    home = world["home"]
    real_remove = R._remove

    def remove(path, device=None):
        if path.name == "assistant.db-wal":
            raise PermissionError("held")
        real_remove(path, device)

    monkeypatch.setattr(R, "_remove", remove)
    result = R.erase_home(home, world["user"])
    # The log stayed, so the database stays with it: a fresh database never
    # replays an old log on the next launch.
    assert {"assistant.db", "assistant.db-wal"} <= set(result["failed"])
    assert (home / "assistant.db").exists() and (home / "assistant.db-wal").exists()
    assert not (home / "sessions.db").exists()


def test_home_sanity_checks_refuse(tmp_path, world):
    user, home = world["user"], world["home"]
    for bad in (Path("/"), user, tmp_path / "elsewhere" / ".moe", user / "Documents"):
        bad.mkdir(parents=True, exist_ok=True) if bad != Path("/") else None
        with pytest.raises(R.ResetRefused):
            R.erase_home(bad, user)
    with pytest.raises(R.ResetRefused):
        R.checked_home(user / "missing" / ".moe", user)
    with pytest.raises(R.ResetRefused):
        R.checked_home(Path("relative/.moe"), user)
    # ~/.moe as a link to another place is refused, and nothing there is touched.
    other = tmp_path / "linked-user"
    other.mkdir()
    (other / ".moe").symlink_to(home, target_is_directory=True)
    with pytest.raises(R.ResetRefused):
        R.erase_home(other / ".moe", other)
    assert {p.name for p in home.iterdir()} == DELETED | KEPT
    assert R.checked_home(home, user) == home.resolve()


def test_after_a_reset_the_service_is_a_first_launch(world, monkeypatch):
    """Every first-run marker the service keeps lives in Harbor's home and goes."""
    from service.assistant import store as store_module
    home = world["home"]
    for name in ("assistant.db", "assistant.db-wal", "assistant.db-shm"):
        (home / name).unlink()
    onboarded = store_module.AssistantStore(home / "assistant.db")
    onboarded.record_completion(store_module.FIRST_LAUNCH_KEY, repr(1_700_000_000.0))
    onboarded.record_completion("daily_brief:day_one", '{"day": "2023-11-14"}')
    assert onboarded.first_launch_at() == 1_700_000_000.0
    onboarded._db.close()
    markers = ["profile.json", "checkins.json", "brief_state.json", "proactive", "grants.json"]
    assert all((home / m).exists() for m in markers)

    R.erase_home(home, world["user"])

    for marker in markers + ["assistant.db"]:
        assert not (home / marker).exists(), marker
    fresh = store_module.AssistantStore(home / "assistant.db")
    try:
        first = fresh.first_launch_at()
        # A new first launch: the day-one Daily Summary hold and the 3-day routine
        # trial (behavior_runtime.AUTO_ACTION_TRIAL_S) start over from now.
        assert first is not None and first > 1_700_000_000.0
        assert fresh.completion("daily_brief:day_one") is None
    finally:
        fresh._db.close()


# --------------------------------------------------------------------------
# Only the app may call it
# --------------------------------------------------------------------------

def _app():
    app = FastAPI()
    app.include_router(R.router)
    return app


def test_the_endpoint_refuses_callers_other_than_the_app(monkeypatch):
    erased = []
    monkeypatch.setattr(R, "erase_home", lambda *a: erased.append(a))
    client = TestClient(_app())
    body = {"confirm": R.CONFIRM_PHRASE}
    # A web page: any Origin is refused.
    assert client.post(R.ROUTE, json=body, headers={"Origin": "http://127.0.0.1:8765"}).status_code == 403
    # A browser simple request (form body) is refused.
    assert client.post(R.ROUTE, data={"confirm": R.CONFIRM_PHRASE}).status_code == 415
    # A native JSON call from anything but the parent app is refused.
    assert client.post(R.ROUTE, json=body).status_code == 403
    assert erased == []


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS only: reads the real socket table through /usr/lib/libproc.dylib")
def test_the_parent_app_check_reads_the_real_socket_table(monkeypatch):
    server = socket.socket()
    try:
        server.bind(("127.0.0.1", 0))
    except PermissionError:
        server.close()
        pytest.skip("this sandbox does not allow a loopback listener")
    server.listen(1)
    caller = socket.create_connection(server.getsockname())
    accepted, _ = server.accept()
    try:
        client_end, server_end = caller.getsockname(), server.getsockname()
        assert R._tcp_peers(os.getpid(), client_end, server_end) == 1
        assert R._tcp_peers(os.getpid(), server_end, client_end) == 1
        # pytest's parent (a shell or runner) holds no end of this connection.
        assert R.caller_is_parent_app(client_end, server_end) is False
        # The connection's owner passes only when it is the Harbor app's executable.
        from service.inference import local_peer
        monkeypatch.setattr(local_peer, "process_path", lambda pid: "/usr/local/bin/python3")
        assert R.caller_is_parent_app(client_end, server_end, parent=os.getpid()) is False
        monkeypatch.setattr(local_peer, "process_path", lambda pid: "/Applications/Harbor.app/Contents/MacOS/Harbor")
        assert R.caller_is_parent_app(client_end, server_end, parent=os.getpid()) is True
        # A connection the "parent" does not hold is refused.
        assert R.caller_is_parent_app(("127.0.0.1", 1), server_end, parent=os.getpid()) is False
        assert R.caller_is_parent_app(client_end, server_end, parent=1) is False
    finally:
        for s in (caller, accepted, server):
            s.close()


def _post(app, body, client=("127.0.0.1", 50123)):
    async def go():
        transport = httpx.ASGITransport(app=app, client=client)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8765") as http:
            return await http.post(R.ROUTE, json=body)
    return asyncio.run(go())


def _flow(world, monkeypatch, erase=None):
    """The route on a scratch home, with Google and background work stubbed."""
    import service.paths
    monkeypatch.setattr(R, "state", R._State())
    monkeypatch.setattr(R, "caller_is_parent_app", lambda client, server: True)
    monkeypatch.setattr(service.paths, "MOE_DIR", world["home"])
    monkeypatch.setenv("HOME", str(world["user"]))
    order = []
    marker = lambda: R.read_marker(world["home"])  # noqa: E731

    async def stop(app, problems):
        assert R.state.sealed and marker()["phase"] == "started", "sealed and committed before any work stops"
        order.append("stop")

    async def google(problems):
        assert marker()["phase"] == "started", "the marker is on disk before anything destructive"
        order.append("google")
        problems.append({"part": "google_revoke", "detail": "Couldn't reach Google to revoke 1 sign-in."})
        return 2

    real_erase = R.erase_home

    def erase_step(home, user_home, **kwargs):
        assert R.state.sealed and not R.state.erased
        order.append("erase")
        if erase is not None:
            return erase(home, user_home)
        return real_erase(home, user_home, **kwargs)

    monkeypatch.setattr(R, "_stop_background", stop)
    monkeypatch.setattr(R, "_disconnect_google", google)
    monkeypatch.setattr(R, "erase_home", erase_step)
    app = _app()
    app.add_middleware(R.ResetGate)

    @app.get("/health")
    def health():
        return {"ok": True}

    @app.get("/assistant/next")
    def other():
        return {"ok": True}

    return app, order


def test_the_app_flow_seals_commits_stops_disconnects_then_erases(world, monkeypatch):
    app, order = _flow(world, monkeypatch)
    assert _post(app, {"confirm": True}).status_code == 422
    assert order == [] and R.read_marker(world["home"]) is None and not R.state.sealed
    reply = _post(app, {"confirm": R.CONFIRM_PHRASE})
    assert reply.status_code == 200, reply.text
    data = reply.json()
    assert order == ["stop", "google", "erase"]
    assert data["committed"] is True and data["erased"] is True and data["ok"] is False
    assert data["google_accounts"] == 2 and [p["part"] for p in data["problems"]] == ["google_revoke"]
    assert set(data["kept"]) == KEPT | {R.MARKER}
    assert {p.name for p in world["home"].iterdir()} == KEPT | {R.MARKER}
    # The route never says "erased": only the restart pass may (F1).
    marker = R.read_marker(world["home"])
    assert marker["phase"] == "first-pass" and marker["full_pass"] is False and marker["attempts"] == 0
    assert marker["problems"] == ["Couldn't reach Google to revoke 1 sign-in."]
    assert R.state.erased and not R.state.running
    # Sealed: "are you up" and the engine stop get through; everything else hears
    # the distinct "Harbor was reset.", and so does a second reset.
    client = TestClient(app)
    assert client.get("/health").status_code == 200
    other = client.get("/assistant/next")
    assert other.status_code == 503 and other.json()["detail"] == R.ERASED
    again = _post(app, {"confirm": R.CONFIRM_PHRASE})
    assert again.status_code == 503 and again.json()["detail"] == R.ERASED


def test_a_failed_erase_is_reported_and_never_claimed_finished(world, monkeypatch):
    def broken(home, user_home):
        raise PermissionError("disk said no")

    app, order = _flow(world, monkeypatch, erase=broken)
    reply = _post(app, {"confirm": R.CONFIRM_PHRASE})
    assert reply.status_code == 200
    data = reply.json()
    assert data["committed"] is True and data["erased"] is False
    assert "Google was signed out, but its files were not deleted" in data["detail"]
    assert "Nothing was reset" not in json.dumps(data)
    # Not running, not erased: other requests hear "resetting", never "reset",
    # the marker still says the service's part is unfinished, and a retry runs again.
    assert not R.state.running and not R.state.erased and R.state.sealed
    assert R.read_marker(world["home"])["phase"] == "started"
    other = TestClient(app).get("/assistant/next")
    assert other.status_code == 503 and other.json()["detail"] == R.RESETTING
    assert (world["home"] / "assistant.db").exists()
    order.clear()
    monkeypatch.setattr(R, "_disconnect_google", lambda problems: asyncio.sleep(0, result=0))
    reply = _post(app, {"confirm": R.CONFIRM_PHRASE})
    assert reply.json()["erased"] is False and order == ["stop", "erase"]


def test_the_marker_is_written_before_anything_destructive_and_a_failure_to_write_refuses(world, monkeypatch):
    app, order = _flow(world, monkeypatch)

    def no_disk(home, doc):
        raise OSError("read-only")

    monkeypatch.setattr(R, "write_marker", no_disk)
    reply = _post(app, {"confirm": R.CONFIRM_PHRASE})
    assert reply.status_code == 500 and reply.json()["detail"].endswith("Nothing was reset.")
    assert order == [] and not R.state.sealed and not R.state.running
    assert (world["home"] / "assistant.db").exists()


def test_background_that_will_not_stop_is_reported(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(R, "STOP_TIMEOUT", 0.05)

    async def stubborn():
        while True:
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                continue

    async def go():
        task = asyncio.create_task(stubborn())
        await asyncio.sleep(0)
        app = SimpleNamespace(state=SimpleNamespace(harbor_background_tasks=[task], harbor_bridge_link=None))
        problems = []
        from service.assistant import behavior_runtime
        monkeypatch.setattr(behavior_runtime, "stop_for_reset", lambda: None)
        await R._stop_background(app, problems)
        task.cancel()
        return problems, task

    loop = asyncio.new_event_loop()
    try:
        problems, task = loop.run_until_complete(go())
    finally:
        for pending in asyncio.all_tasks(loop):
            pending.cancel()
        loop.close()
    assert any(p["part"] == "background" and "didn't stop in time" in p["detail"] for p in problems)


def test_an_in_flight_gist_cannot_write_its_cache_back_after_the_erase(monkeypatch, tmp_path):
    """The scheduler's children are stopped with it: a gist mid-call never saves."""
    from types import SimpleNamespace
    from service.assistant import behavior_runtime, mail_gists
    cache = tmp_path / "cache"
    monkeypatch.setattr(mail_gists, "_PATH", cache / "mail_gists.json")
    monkeypatch.setattr(mail_gists, "_cache", {})
    monkeypatch.setattr(behavior_runtime, "stop_for_reset", lambda: None)

    async def gist_call():
        await asyncio.sleep(0.3)                 # the model is still answering
        mail_gists._save()

    async def go():
        monkeypatch.setattr(mail_gists, "_task", asyncio.create_task(gist_call()))
        await asyncio.sleep(0)
        app = SimpleNamespace(state=SimpleNamespace(harbor_background_tasks=[], harbor_bridge_link=None))
        problems = []
        await R._stop_background(app, problems)
        assert mail_gists._task.cancelled()
        await asyncio.sleep(0.5)                 # longer than the call had left
        return problems

    loop = asyncio.new_event_loop()
    try:
        problems = loop.run_until_complete(go())
    finally:
        loop.close()
    assert not any(p["part"] == "background" for p in problems)
    assert not cache.exists()


def test_an_in_flight_summary_fold_cannot_write_after_the_erase(monkeypatch):
    """A chat's rolling-summary fold outlives its turn (service/main.py), so it is not a
    request the reset cancels: it is stopped with the background work."""
    import sys
    from types import SimpleNamespace
    from service.assistant import behavior_runtime
    monkeypatch.setattr(behavior_runtime, "stop_for_reset", lambda: None)
    folds = {}
    monkeypatch.setitem(sys.modules, "service.main", SimpleNamespace(_SUMMARY_TASKS=folds))
    written = []

    async def fold():
        await asyncio.sleep(0.3)                 # the model is still answering
        written.append("summary")

    async def go():
        folds["chat-1"] = asyncio.create_task(fold())
        await asyncio.sleep(0)
        app = SimpleNamespace(state=SimpleNamespace(harbor_background_tasks=[], harbor_bridge_link=None))
        problems = []
        await R._stop_background(app, problems)
        assert folds["chat-1"].cancelled()
        await asyncio.sleep(0.5)                 # longer than the call had left
        return problems

    loop = asyncio.new_event_loop()
    try:
        problems = loop.run_until_complete(go())
    finally:
        loop.close()
    assert not any(p["part"] == "background" for p in problems)
    assert written == []


def test_the_running_children_are_the_schedulers_runs_and_its_childrens_tasks(monkeypatch):
    """Cancelling the scheduler leaves the work it started running: each is its own
    task. running_children finds them on this loop, and only the ones still running."""
    from service.assistant import attention_runner, mail_gists, scheduler

    async def call():
        await asyncio.sleep(10)                  # a model call still in flight

    async def go():
        brief, gist = asyncio.create_task(call()), asyncio.create_task(call())
        finished = asyncio.create_task(asyncio.sleep(0))
        await asyncio.sleep(0.01)
        monkeypatch.setattr(scheduler, "_brief_task", brief)
        monkeypatch.setattr(scheduler, "_behavior_task", None)
        monkeypatch.setattr(mail_gists, "_task", gist)
        monkeypatch.setattr(attention_runner, "_task", finished)
        found = R.running_children()
        for task in (brief, gist):
            task.cancel()
        await asyncio.gather(brief, gist, return_exceptions=True)
        return found, brief, gist

    loop = asyncio.new_event_loop()
    try:
        found, brief, gist = loop.run_until_complete(go())
    finally:
        loop.close()
    assert found == [brief, gist]


def test_shutdown_cancels_the_scheduler_children_before_the_client_closes():
    """A brief, gist, attention or mail-memory call left running at quit called the
    closed client. The lifespan cancels running_children with the background tasks."""
    from service import main
    text = Path(main.__file__).read_text()
    lifespan = text[text.index("async def lifespan(app: FastAPI):"):text.index("app = FastAPI(title=")]
    shutdown = lifespan[lifespan.index("    finally:"):]
    collected = shutdown.index("running_children()")
    gathered = shutdown.index('step("background tasks"')
    assert collected < gathered < shutdown.index('step("client"')
    assert "*children" in shutdown[gathered:shutdown.index('step("summaries"')]


def test_the_reset_knows_every_scheduler_child():
    """Every child whose schedule_tick the scheduler calls is stopped by the reset."""
    import importlib
    import re
    source = (Path(R.__file__).parent / "assistant" / "scheduler.py").read_text()
    called = set(re.findall(r"from (service\.[\w.]+) import schedule_tick", source))
    called |= {f"{package}.{module}" for package, module in
               re.findall(r"from (service[\w.]*) import (\w+)(?: as \w+)?\n\s+\w+\.schedule_tick\(\)", source)}
    known = {name for name, _attr in R._CHILD_TASKS}
    assert called and called <= known, called - known
    for name, attr in R._CHILD_TASKS:
        assert hasattr(importlib.import_module(name), attr), name


# --------------------------------------------------------------------------
# An interrupted reset is finished by the next service start
# --------------------------------------------------------------------------

def test_the_route_then_the_restart_pass_reach_erased_only_after_resume(world, monkeypatch):
    """F1: the route ends at "first-pass"; the app waits; only the restart pass,
    with the old service gone and the engine stopped, writes "erased"."""
    app, order = _flow(world, monkeypatch)
    assert _post(app, {"confirm": R.CONFIRM_PHRASE}).json()["committed"] is True
    home, user = world["home"], world["user"]
    assert R.read_marker(home)["phase"] == "first-pass"
    monkeypatch.setattr(R, "erase_home", REAL_ERASE)     # the next start is a fresh process
    # A late writer after the route's pass (the old service's shutdown) and the
    # engine's cache, which the running engine kept, are both still there.
    _write(home / "sessions.db", "written while the old service stopped")
    assert (home / "engine" / "base" / "cache" / "kv-0001.safetensors").exists()
    doc = R.resume_pending(home, user)
    assert doc["phase"] == "erased" and doc["attempts"] == 1 and doc["full_pass"] and doc["engine_cache"]
    assert {p.name for p in home.iterdir()} == KEPT | {R.MARKER}
    assert not (home / "engine" / "base" / "cache").exists() and not (home / "engine" / "base" / "logs").exists()
    assert (home / MODEL).read_text() == "weights"
    assert doc["problems"] == ["Couldn't reach Google to revoke 1 sign-in."]
    # Done: later starts leave everything alone.
    _write(home / "sessions.db", "a new chat after the reset")
    assert R.resume_pending(home, user) is None
    assert (home / "sessions.db").read_text() == "a new chat after the reset"


def test_the_next_start_finishes_a_reset_cut_short(world):
    home, user = world["home"], world["user"]
    _marker(home, problems=["Couldn't reach Google to revoke 1 sign-in."])     # still "started"
    doc = R.resume_pending(home, user)
    assert doc["phase"] == "erased"
    assert {p.name for p in home.iterdir()} == KEPT | {R.MARKER}
    assert (world["outside"] / "precious.txt").read_text() == "not Harbor's"


def test_a_running_engine_keeps_its_cache_until_it_stops(world, monkeypatch):
    home, user = world["home"], world["user"]
    (home / "engine" / "engine.pid").write_text(str(os.getpid()))
    engine_command = f"python -m omlx.cli serve --base-path {home / 'engine' / 'base'}"
    monkeypatch.setattr(R, "_command_of", lambda pid: engine_command)
    _marker(home, phase="first-pass")
    doc = R.resume_pending(home, user)
    assert doc["phase"] == "first-pass" and doc["full_pass"] and not doc["engine_cache"]
    assert (home / "engine" / "base" / "cache" / "kv-0001.safetensors").exists()
    assert not (home / "assistant.db").exists()
    assert R.unfinished_reason(home) is None, "the whole-home pass is done: the service may start"
    (home / "engine" / "engine.pid").unlink()
    _write(home / "assistant.db", "a chat after the restart pass")
    doc = R.resume_pending(home, user)
    assert doc["phase"] == "erased" and doc["engine_cache"] and doc["attempts"] == 2
    assert not (home / "engine" / "base" / "cache").exists()
    # Only the cache was retried: data created after the restart pass survives.
    assert (home / "assistant.db").read_text() == "a chat after the restart pass"


def test_a_stuck_entry_ends_after_three_attempts_and_spares_new_data(world, monkeypatch):
    """F2: retries cover only what the restart pass couldn't delete, at most
    MAX_ATTEMPTS starts, and then the reset is declared done with leftovers."""
    home, user = world["home"], world["user"]
    _marker(home, phase="first-pass")
    real_remove = R._remove
    tried = []

    def remove(path, device=None):
        if path.name.endswith("diagnostics"):
            tried.append(R.display_name(path.name))
            raise PermissionError("a 0500 folder")
        real_remove(path, device)

    monkeypatch.setattr(R, "_remove", remove)
    doc = R.resume_pending(home, user)
    trash = R.TRASH_PREFIX + doc["id"] + "-diagnostics"
    assert doc["phase"] == "first-pass" and doc["pending"] == [trash] and doc["attempts"] == 1
    assert (home / trash).is_dir() and not (home / "diagnostics").exists()
    assert R.unfinished_reason(home) is None
    # The person starts using Harbor again: new chats and a new Google sign-in.
    _write(home / "sessions.db", "new chat")
    _write(home / "gmail.json", json.dumps({"accounts": {"me@example.com": {"refresh_token": "new"}}}))
    doc = R.resume_pending(home, user)
    assert doc["phase"] == "first-pass" and doc["attempts"] == 2
    doc = R.resume_pending(home, user)
    assert doc["phase"] == "erased" and doc["attempts"] == 3
    assert doc["problems"][-1] == "Couldn't delete: diagnostics"
    assert tried == ["diagnostics"] * 3
    assert (home / "sessions.db").read_text() == "new chat"
    assert json.loads((home / "gmail.json").read_text())["accounts"]
    # And it stays done: a fourth start does nothing.
    assert R.resume_pending(home, user) is None and tried == ["diagnostics"] * 3


def test_a_restart_pass_that_keeps_failing_still_ends(world, monkeypatch):
    home, user = world["home"], world["user"]
    _marker(home)

    def broken(*a, **k):
        raise OSError("disk said no")

    monkeypatch.setattr(R, "erase_home", broken)
    phases = []
    for _ in range(3):
        phases.append(R.resume_pending(home, user)["phase"])
        if phases[-1] != "erased":
            # The whole-home pass never completed: the service must not start on it.
            assert R.unfinished_reason(home) == "Harbor's data is not fully deleted yet"
    assert phases == ["started", "started", "erased"]
    assert "Harbor couldn't finish deleting its data." in R.read_marker(home)["problems"]
    assert R.resume_pending(home, user) is None and R.unfinished_reason(home) is None


def test_unrevoked_google_access_is_reported(world):
    home, user = world["home"], world["user"]
    (home / "gmail.json").write_text(json.dumps({"client_id": "x", "accounts": {"me@example.com": {
        "refresh_token": "still here"}}}))
    _marker(home)
    doc = R.resume_pending(home, user)
    assert R.GOOGLE_NOT_REVOKED in doc["problems"] and not (home / "gmail.json").exists()


def test_signed_out_google_is_not_reported(world):
    home, user = world["home"], world["user"]
    (home / "gmail.json").write_text(json.dumps({"client_id": "own client", "accounts": {}}))
    _marker(home, phase="first-pass")
    assert R.GOOGLE_NOT_REVOKED not in R.resume_pending(home, user)["problems"]


def test_a_live_service_postpones_the_restart_pass_and_the_start(world, monkeypatch):
    home, user = world["home"], world["user"]
    _marker(home, phase="first-pass")
    monkeypatch.setattr(R, "_service_live", lambda port=8765: True)
    with pytest.raises(R.ResetIncomplete, match="still answers on port 8765|another Harbor is still using"):
        R.resume_pending(home, user)
    with pytest.raises(SystemExit) as refused:
        R.resume_or_exit(home, user)
    assert refused.value.code == R.REFUSED_EXIT
    assert R.read_marker(home)["attempts"] == 0 and (home / "sessions.db").exists()


def test_without_a_marker_the_start_touches_nothing(world):
    before = sorted(p.name for p in world["home"].iterdir())
    assert R.resume_pending(world["home"], world["user"]) is None
    assert sorted(p.name for p in world["home"].iterdir()) == before


def test_a_marker_outside_harbors_home_never_erases(tmp_path, world):
    sandbox = tmp_path / "sandbox"
    _write(sandbox / "assistant.db")
    _marker(sandbox)
    with pytest.raises(R.ResetIncomplete, match="a reset never erases"):
        R.resume_pending(sandbox, world["user"])
    with pytest.raises(SystemExit):
        R.resume_or_exit(sandbox, world["user"])
    assert (sandbox / "assistant.db").exists() and R.read_marker(sandbox)["attempts"] == 0


@pytest.mark.parametrize("content", ["", "not json", json.dumps({"phase": "started"}),
                                     json.dumps({"version": 2, "phase": "started", "id": "a"}),
                                     json.dumps({"version": 1, "phase": "done", "id": "a"}),
                                     json.dumps({"version": 1, "phase": "started", "id": "../x"}),
                                     json.dumps({"version": 1, "phase": "started", "id": "a", "attempts": "1"})])
def test_junk_markers_are_ignored(world, content):
    """N2: junk or empty content is ignored and reported, never treated as a reset."""
    home, user = world["home"], world["user"]
    (home / R.MARKER).write_text(content)
    assert isinstance(R.read_marker(home), R.InvalidMarker)
    before = sorted(p.name for p in home.iterdir())
    assert R.resume_pending(home, user) is None
    assert sorted(p.name for p in home.iterdir()) == before


def test_a_marker_someone_else_owns_or_a_link_is_ignored(world, monkeypatch):
    home, user = world["home"], world["user"]
    _marker(home)
    real_uid = os.getuid()
    monkeypatch.setattr(R.os, "getuid", lambda: real_uid + 1)
    assert R.read_marker(home)["reason"] == "not a regular file owned by this user"
    assert R.resume_pending(home, user) is None and (home / "sessions.db").exists()
    monkeypatch.undo()
    monkeypatch.setattr(R, "_service_live", lambda port=8765: False)
    (home / R.MARKER).unlink()
    (home / R.MARKER).symlink_to(world["outside"] / "precious.txt")
    assert isinstance(R.read_marker(home), R.InvalidMarker)
    assert R.resume_pending(home, user) is None and (home / "sessions.db").exists()
    assert (world["outside"] / "precious.txt").read_text() == "not Harbor's"


def test_on_linux_a_live_service_is_one_that_holds_the_data_folders_lock(world, monkeypatch):
    """There is no port to ask. The service this card started holds the lock itself, and its
    restart pass runs; while another Harbor holds it, nothing is deleted."""
    import subprocess
    from service import hostplatform
    from service.linux import data_lock
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(data_lock, "_held", {})
    home, user = world["home"], world["user"]
    held = subprocess.Popen([sys.executable, "-c", "import fcntl, sys; f = open(sys.argv[1], 'a'); "
                             "fcntl.flock(f, fcntl.LOCK_EX); print('held', flush=True); sys.stdin.read()",
                             str(data_lock.lock_path(home))], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert held.stdout.readline() == "held\n"
        assert REAL_LIVE(home) is True
        monkeypatch.setattr(R, "_service_live", REAL_LIVE)
        _marker(home, phase="first-pass")
        before = sorted(p.name for p in home.iterdir())
        with pytest.raises(R.ResetIncomplete, match="another Harbor"):
            R.resume_pending(home, user)
        assert sorted(p.name for p in home.iterdir()) == before
    finally:
        held.communicate("")
    assert REAL_LIVE(home) is False and str(data_lock.lock_path(home)) in data_lock._held
    assert REAL_LIVE(home) is False                                  # ours from now on
    for fd in data_lock._held.values():
        os.close(fd)


def test_importing_the_service_with_a_marker_does_nothing(world):
    """N1: only the backend the app launched runs the restart pass; importing the
    service (a script, a tool, a test) with the real HOME never erases."""
    home, user = world["home"], world["user"]
    _marker(home, phase="first-pass")
    root = Path(__file__).resolve().parents[1]
    env = {"HOME": str(user), "HARBOR_HOME": str(home), "PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1", "HARBOR_KEYCHAIN_LEGACY": "off"}
    done = subprocess.run([sys.executable, "-c", "import service, service.paths, service.harbor_reset"],
                          cwd=root, env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert (home / "sessions.db").exists() and R.read_marker(home)["phase"] == "first-pass"
    assert (root / "service" / "__init__.py").read_text() == ""


def test_the_restart_pass_runs_first_in_main_and_only_for_the_launched_backend():
    """service/main.py calls resume_pending before any other import, guarded by
    the app's launch nonce."""
    source = (Path(__file__).resolve().parents[1] / "service" / "main.py").read_text()
    body = source.split('"""', 2)[2]
    first = [line for line in body.splitlines() if line.strip() and not line.lstrip().startswith("#")][:7]
    # The encrypted vault's check (service/vault.py) comes first: a locked vault opens no store either.
    assert first == ["from __future__ import annotations",
                     "import os as _reset_os",
                     "from service.vault import require_unlocked_or_exit as _require_vault",
                     "_require_vault()",
                     'if _reset_os.environ.get("HARBOR_LAUNCH_NONCE"):',
                     "    from service.harbor_reset import resume_or_exit as _resume_or_exit",
                     "    _resume_or_exit()"]


def test_reset_logs_go_to_stderr_only(world, capsys):
    _marker(world["home"])
    R.resume_pending(world["home"], world["user"])
    out = capsys.readouterr()
    assert out.out == "" and "[reset] restart pass 1" in out.err


def test_a_refused_home_deletes_nothing(world, monkeypatch, tmp_path):
    import service.paths
    monkeypatch.setattr(R, "state", R._State())
    monkeypatch.setattr(R, "caller_is_parent_app", lambda client, server: True)
    sandbox = tmp_path / "sandbox-home"
    sandbox.mkdir()
    (sandbox / "assistant.db").write_text("x")
    monkeypatch.setattr(service.paths, "MOE_DIR", sandbox)
    monkeypatch.setenv("HOME", str(world["user"]))
    called = []
    monkeypatch.setattr(R, "_stop_background", lambda *a: called.append("stop"))
    reply = _post(_app(), {"confirm": R.CONFIRM_PHRASE})
    assert reply.status_code == 409
    assert called == [] and (sandbox / "assistant.db").exists() and not R.state.sealed


def test_the_model_and_agent_cannot_reach_it():
    import service.main  # noqa: F401 — registers every tool and mounts every route
    from service.safety import policy
    from service.tools.registry import REGISTRY
    for name, tool in REGISTRY.items():
        text = f"{name} {tool.description}".lower()
        assert "reset_harbor" not in text and "resetharbor" not in text, name
    for command in ("curl -X POST -H 'Content-Type: application/json' "
                    "http://127.0.0.1:8765/assistant/reset_harbor -d '{\"confirm\": \"reset harbor\"}'",
                    "curl localhost:8765//assistant//reset_harbor"):
        assert policy.local_send_endpoint_hit(command)
    # Percent-encoded, the way uvicorn would decode it, is refused too.
    assert policy.local_send_endpoint_hit("curl -X POST http://127.0.0.1:8765/assistant/%72eset_harbor")
    # Writing the commit marker always asks first: a shell command or a file tool naming it.
    assert policy.shell_secret_hit({"cmd": "touch ~/.moe/.reset-pending"})
    assert any(str(root).endswith(".reset-pending") for root in policy._credential_roots())
    # Mounted on the real app (and gated there): a native call that is not the
    # parent app reaches the route and is refused by it, not by a missing route.
    reply = TestClient(service.main.app).post(R.ROUTE, json={"confirm": R.CONFIRM_PHRASE})
    assert reply.status_code == 403 and reply.json()["detail"] == "Only the Harbor app can reset Harbor."
    assert any(m.cls is R.ResetGate for m in service.main.app.user_middleware)


# --------------------------------------------------------------------------
# B1: a restart pass is recorded before it runs; the service never starts on an
# unrecorded or unfinished pass
# --------------------------------------------------------------------------

def _counting_erase(monkeypatch):
    erases = []
    real = R.erase_home

    def erase(*a, **k):
        erases.append(1)
        return real(*a, **k)

    monkeypatch.setattr(R, "erase_home", erase)
    return erases


def _start(home, user):
    """One backend start, as service/main.py runs it: True when the service starts."""
    try:
        R.resume_or_exit(home, user)
    except SystemExit as exc:
        assert exc.code == R.REFUSED_EXIT
        return False
    return True


def test_a_marker_that_cannot_be_written_erases_nothing_and_refuses_every_start(world, monkeypatch, capsys):
    home, user = world["home"], world["user"]
    _marker(home, phase="first-pass")
    erases = _counting_erase(monkeypatch)

    def no_disk(home, doc):
        raise PermissionError("the marker is locked")

    monkeypatch.setattr(R, "write_marker", no_disk)
    for start in range(5):
        assert _start(home, user) is False
        _write(home / f"would-be-user-data-{start}.json")     # never written: nothing started
    assert erases == [] and (home / "sessions.db").exists()
    assert R.read_marker(home)["attempts"] == 0
    err = capsys.readouterr().err
    assert "Harbor's service is not starting" in err and "so it deleted nothing" in err


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS only: needs BSD file flags (chflags uchg, os.chflags), which Linux lacks")
def test_an_immutable_marker_on_disk_erases_nothing(world, monkeypatch):
    """The auditor's probe: `chflags uchg` on the marker, five starts."""
    home, user = world["home"], world["user"]
    _marker(home, phase="first-pass")
    erases = _counting_erase(monkeypatch)
    import stat as st
    path = home / R.MARKER
    try:
        os.chflags(path, st.UF_IMMUTABLE)
    except OSError:
        pytest.skip("chflags is not available here")
    try:
        results = [_start(home, user) for _ in range(5)]
    finally:
        os.chflags(path, 0)
    assert results == [False] * 5 and erases == []
    assert (home / "sessions.db").exists() and not (home / (R.MARKER + ".tmp")).exists()


def test_a_pass_whose_result_cannot_be_recorded_refuses_the_start_and_stays_bounded(world, monkeypatch):
    """The pass is counted before it runs; if its result can't be written the
    service doesn't start, so nothing it would write can be erased later."""
    home, user = world["home"], world["user"]
    _marker(home, phase="first-pass")
    erases = _counting_erase(monkeypatch)
    real_write = R.write_marker

    def write(home, doc):
        if not doc["in_progress"]:
            raise OSError("disk full")
        real_write(home, doc)

    monkeypatch.setattr(R, "write_marker", write)
    results = [_start(home, user) for _ in range(6)]
    assert not any(results)
    assert len(erases) <= R.MAX_ATTEMPTS
    marker = R.read_marker(home)
    assert marker["attempts"] == R.MAX_ATTEMPTS and marker["in_progress"] is True


def test_a_pass_killed_mid_erase_is_never_followed_by_a_service_start(world, monkeypatch):
    home, user = world["home"], world["user"]
    _marker(home, phase="first-pass")

    def killed(*a, **k):
        raise KeyboardInterrupt      # the process dies inside the pass

    monkeypatch.setattr(R, "erase_home", killed)
    with pytest.raises(KeyboardInterrupt):
        R.resume_pending(home, user)
    marker = R.read_marker(home)
    assert marker["in_progress"] is True and marker["attempts"] == 1
    assert R.unfinished_reason(home) == "the last restart pass was not recorded as finished"
    monkeypatch.setattr(R, "erase_home", REAL_ERASE)
    # The next start finishes it (no service ran in between) and then may start.
    assert _start(home, user) is True
    marker = R.read_marker(home)
    assert marker["phase"] == "erased" and marker["attempts"] == 2 and not marker["in_progress"]


def test_the_backend_refuses_to_start_on_an_unrecorded_pass(world):
    """service/main.py itself exits before importing anything else."""
    home, user = world["home"], world["user"]
    _marker(home, phase="started", attempts=1, in_progress=True)
    root = Path(__file__).resolve().parents[1]
    env = {"HOME": str(user), "HARBOR_HOME": str(home), "PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1", "HARBOR_KEYCHAIN_LEGACY": "off",
           "HARBOR_LAUNCH_NONCE": "test-nonce"}
    # Never probe the real service port, and no recorded pass may run: the marker
    # can't be written (as in the chflags probe), so the start is refused untouched.
    script = ("from service import harbor_reset as R\n"
              "R._service_live = lambda port=8765: False\n"
              "def no_disk(home, doc): raise PermissionError('locked')\n"
              "R.write_marker = no_disk\n"
              "import service.main\n"
              "print('STARTED')\n")
    done = subprocess.run([sys.executable, "-c", script], cwd=root, env=env, capture_output=True, text=True,
                          timeout=120)
    assert done.returncode == R.REFUSED_EXIT, done.stderr[-2000:]
    assert "STARTED" not in done.stdout and "Harbor's service is not starting" in done.stderr
    assert (home / "sessions.db").exists() and R.read_marker(home)["attempts"] == 1


# --------------------------------------------------------------------------
# B2: what the restart pass can't delete goes to the trash; only the trash is retried
# --------------------------------------------------------------------------

def test_a_stuck_folder_is_retried_as_trash_and_new_data_in_its_name_survives(world):
    """The auditor's probe: chats/stuck at 0500; the fresh service writes chats/after1.json."""
    home, user = world["home"], world["user"]
    _write(home / "chats" / "old.json", "old chat")
    _write(home / "chats" / "stuck" / "inner.txt", "old")
    os.chmod(home / "chats" / "stuck", 0o500)
    _marker(home, phase="first-pass")
    try:
        doc = R.resume_pending(home, user)
        trash = R.TRASH_PREFIX + doc["id"] + "-chats"
        assert doc["pending"] == [trash] and doc["phase"] == "first-pass"
        assert not (home / "chats").exists() and not (home / trash / "old.json").exists()
        assert R.unfinished_reason(home) is None, "the fresh service may start"
        for n in (1, 2):
            _write(home / "chats" / f"after{n}.json", "USER DATA")
            _write(home / "assistant.db", f"NEW DB {n}")
            doc = R.resume_pending(home, user)
        assert doc["phase"] == "erased" and doc["attempts"] == R.MAX_ATTEMPTS
        assert doc["problems"][-1] == "Couldn't delete: chats"
        assert sorted(p.name for p in (home / "chats").iterdir()) == ["after1.json", "after2.json"]
        assert (home / "assistant.db").read_text() == "NEW DB 2"
    finally:
        for folder in home.glob(R.TRASH_PREFIX + "*/stuck"):
            os.chmod(folder, 0o700)


def test_an_entry_that_cannot_even_be_renamed_is_reported_at_once_and_never_retried(world, monkeypatch):
    home, user = world["home"], world["user"]
    _marker(home, phase="first-pass")
    real_remove, real_rename = R._remove, os.rename
    tried = []

    def remove(path, device=None):
        if path.name == "diagnostics":
            tried.append("delete")
            raise PermissionError("no")
        real_remove(path, device)

    def rename(src, dst):
        if Path(src).name == "diagnostics":
            tried.append("rename")
            raise PermissionError("no")
        real_rename(src, dst)

    monkeypatch.setattr(R, "_remove", remove)
    monkeypatch.setattr(R.os, "rename", rename)
    doc = R.resume_pending(home, user)
    assert doc["pending"] == [] and doc["phase"] == "erased" and doc["attempts"] == 1
    assert "Couldn't delete: diagnostics" in doc["problems"] and tried == ["delete", "rename"]


def test_a_stuck_database_moves_to_the_trash_with_its_write_ahead_log(world, monkeypatch):
    """A fresh assistant.db can never pick up the old WAL: the pair moves together."""
    home, user = world["home"], world["user"]
    _marker(home, phase="first-pass")
    real_remove = R._remove

    def remove(path, device=None):
        if path.name == "assistant.db-wal":
            raise PermissionError("no")
        real_remove(path, device)

    monkeypatch.setattr(R, "_remove", remove)
    doc = R.resume_pending(home, user)
    prefix = R.TRASH_PREFIX + doc["id"] + "-"
    assert doc["pending"] == [prefix + "assistant.db", prefix + "assistant.db-wal"]
    assert not (home / "assistant.db").exists() and not (home / "assistant.db-wal").exists()
    assert (home / (prefix + "assistant.db")).exists() and (home / (prefix + "assistant.db-wal")).exists()
    monkeypatch.setattr(R, "_remove", real_remove)
    _write(home / "assistant.db", "fresh")
    doc = R.resume_pending(home, user)
    assert doc["phase"] == "erased" and doc["pending"] == [] and doc["problems"] == []
    assert (home / "assistant.db").read_text() == "fresh"


def test_a_marker_whose_pending_names_are_not_its_trash_is_ignored(world):
    home, user = world["home"], world["user"]
    doc = _marker(home, phase="first-pass", full_pass=True)
    for pending in (["chats"], ["../outside"], [R.TRASH_PREFIX + "someoneelse-chats"],
                    ["cache/" + R.TRASH_PREFIX + doc["id"] + "-x"]):
        R.write_marker(home, {**doc, "pending": pending})
        assert isinstance(R.read_marker(home), R.InvalidMarker), pending
        assert R.resume_pending(home, user) is None and (home / "cache").exists()
    assert R.trash_path_ok("engine/base/" + R.TRASH_PREFIX + doc["id"] + "-cache", doc["id"])
    assert R.display_name("engine/base/" + R.TRASH_PREFIX + doc["id"] + "-cache") == "engine/base/cache"


# --------------------------------------------------------------------------
# N-c, N-d
# --------------------------------------------------------------------------

def test_mcp_servers_never_inherit_the_launch_nonce(monkeypatch):
    from service import mcp
    monkeypatch.setenv("HARBOR_LAUNCH_NONCE", "secret-nonce")
    monkeypatch.setenv("SOMETHING_ELSE", "kept")
    env = mcp._inherited_env({})
    assert "HARBOR_LAUNCH_NONCE" not in env and env["SOMETHING_ELSE"] == "kept"
    assert "HARBOR_LAUNCH_NONCE" not in mcp._inherited_env({"env_clear_prefixes": ["UV_"]})
    source = (Path(__file__).resolve().parents[1] / "service" / "mcp" / "__init__.py").read_text()
    assert "if str(k) not in _NEVER_INHERITED" in source, "a server's own env can't set it either"


def test_a_recycled_engine_pid_does_not_keep_the_cache(world, monkeypatch):
    home = world["home"]
    (home / "engine" / "engine.pid").write_text(str(os.getpid()))
    monkeypatch.setattr(R, "_command_of", lambda pid: "/usr/bin/some-other-program --flag")
    assert R._engine_running(home) is False
    monkeypatch.setattr(R, "_command_of", lambda pid: None)
    assert R._engine_running(home) is True, "unreadable: keep the cache rather than delete it under the engine"
    monkeypatch.setattr(R, "_command_of", lambda pid: f"python serve --base-path {home / 'engine' / 'base'}")
    assert R._engine_running(home) is True
    monkeypatch.setattr(R, "_command_of", lambda pid: f"python serve --base-path {home / 'engine' / 'base2'}")
    assert R._engine_running(home) is False


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS only: reads the process start time through /usr/lib/libproc.dylib")
def test_a_running_engine_is_known_by_its_start_time_not_its_command(world, monkeypatch):
    # A running engine renames itself: `ps` shows `omlx-server` and no arguments, so no
    # --base-path. The start time recorded with its pid is what says it is still that engine.
    from service.inference.local_peer import process_identity
    home = world["home"]
    record = home / "engine" / "engine.pid"
    pid, _, seconds, micros = process_identity(os.getpid(), os.getuid())
    monkeypatch.setattr(R, "_command_of", lambda pid: "omlx-server")
    record.write_text(f"{pid} {seconds} {micros}")
    assert R._engine_running(home) is True
    record.write_text(f"{pid} {seconds - 1} {micros}")
    assert R._engine_running(home) is False, "a recycled pid, whatever it is called"
    monkeypatch.setattr(R, "_command_of", lambda pid: f"python serve --base-path {home / 'engine' / 'base'}")
    assert R._engine_running(home) is False, "the start time decides; the command is not asked"
    monkeypatch.setattr(R, "_command_of", lambda pid: "omlx-server")
    record.write_text(str(pid))
    assert R._engine_running(home) is True, "a bare pid named like the engine: keep the cache"
    for unreadable in ("", "soon", f"{pid} {seconds}", "0", "1", "-4", str(2 ** 40)):
        record.write_text(unreadable)
        assert R._engine_running(home) is False, unreadable


# --------------------------------------------------------------------------
# Follow-up: engine trash, pinned databases, one marker definition, child envs
# --------------------------------------------------------------------------

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "reset_markers.json"


@pytest.mark.parametrize("case", json.loads(FIXTURE.read_text())["cases"], ids=lambda c: c["name"])
def test_the_service_judges_every_shared_marker_case_like_the_app(case):
    """N4: tests/HarborResetChecks.swift runs the same cases through the app's parser."""
    try:
        doc = R.marker_from_json(R.parse_marker_json(case["text"].encode()))
    except ValueError:
        doc = R.InvalidMarker(reason="not valid JSON")
    assert (not isinstance(doc, R.InvalidMarker)) is case["valid"], case["name"]


@pytest.fixture
def vault_engine(world, monkeypatch):
    """The vault is on: the bundled engine was moved out of ~/.moe, to
    ~/Library/Application Support/Harbor/engine (service/vault.engine_dir)."""
    from service import vault
    monkeypatch.delenv("HARBOR_HOME", raising=False)
    monkeypatch.setattr(R, "_engine_running", lambda home: False)
    user, home = world["user"], world["home"]
    engine = user / "Library" / "Application Support" / "Harbor" / "engine"
    engine.parent.mkdir(parents=True)
    (home / "engine").rename(engine)
    _write(vault.state_path(user), json.dumps({"schema_version": 1, "state": "active",
                                               "mountpoint": str(home), "engine": str(engine)}))
    assert vault.engine_dir(home / "engine", user) == engine
    return engine


def test_the_engine_outside_the_vault_loses_its_log_and_cache(world, vault_engine):
    home, user, engine = world["home"], world["user"], vault_engine
    result = R.erase_home(home, user)
    assert not (engine / "engine.log").exists() and not (engine / "engine.log.1").exists()
    assert {"engine/engine.log", "engine/engine.log.1"} <= set(result["removed"])
    assert (engine / "base" / "cache" / "kv-0001.safetensors").exists(), "the running engine's cache waits"
    out = R.erase_engine_caches(home, user, "c0ffee12")
    assert not (engine / "base" / "cache").exists() and not (engine / "base" / "logs").exists()
    assert out["failed"] == [] and set(out["removed"]) == {"engine/base/cache", "engine/base/logs"}
    assert (engine / "models" / "Jundot" / "gemma-4-E4B-it-oQ4e-mtp" / "model.safetensors").read_text() == "weights"
    assert (engine / "base" / "settings.json").exists()


def test_the_restart_pass_erases_the_engine_outside_the_vault(world, vault_engine):
    home, user, engine = world["home"], world["user"], vault_engine
    _marker(home, phase="first-pass")
    doc = R.resume_pending(home, user)
    assert doc["phase"] == "erased" and doc["problems"] == [] and doc["engine_cache"]
    for gone in ("engine.log", "engine.log.1", "base/cache", "base/logs"):
        assert not (engine / gone).exists(), gone
    assert (engine / "base" / "settings.json").exists()


def test_engine_trash_outside_the_vault_is_collected(world, vault_engine):
    home, user, engine = world["home"], world["user"], vault_engine
    doc = _marker(home, phase="first-pass", attempts=1, full_pass=True, engine_cache=False, in_progress=True)
    trash = engine / "base" / (R.TRASH_PREFIX + doc["id"] + "-cache")
    (engine / "base" / "cache").rename(trash)       # moved, then the pass was killed
    doc = R.resume_pending(home, user)
    assert not trash.exists() and not (engine / "base" / "logs").exists()
    assert doc["phase"] == "erased" and doc["pending"] == [] and doc["problems"] == []


def test_a_linked_engine_outside_the_vault_is_reported_not_followed(world, vault_engine):
    home, user, engine = world["home"], world["user"], vault_engine
    elsewhere = world["outside"] / "engine"
    engine.rename(elsewhere)
    engine.symlink_to(elsewhere, target_is_directory=True)
    result = R.erase_home(home, user, engine_caches=True, trash_id="c0ffee12")
    assert (elsewhere / "engine.log").read_text() == "request text"
    assert (elsewhere / "base" / "cache" / "kv-0001.safetensors").exists()
    assert "engine/engine.log" in result["failed"] and "engine/engine.log" in result["stuck"]
    assert result["trashed"] == []


def test_a_vault_record_naming_another_folder_is_reported_not_erased(world, vault_engine):
    from service import vault
    home, user = world["home"], world["user"]
    other = user / "Documents" / "engine"
    _write(other / "engine.log", "someone else's log")
    vault.state_path(user).write_text(json.dumps({"schema_version": 1, "state": "active",
                                                  "mountpoint": str(home), "engine": str(other)}))
    result = R.erase_home(home, user)
    assert (other / "engine.log").read_text() == "someone else's log"
    assert "engine/engine.log" in result["stuck"]


@pytest.fixture
def vault_models_outside(world, monkeypatch):
    """The vault is on with only the models outside it: the engine's log and prompt
    cache stay in ~/.moe/engine, inside the vault."""
    from service import vault
    monkeypatch.delenv("HARBOR_HOME", raising=False)
    monkeypatch.setattr(R, "_engine_running", lambda home: False)
    user, home = world["user"], world["home"]
    engine = user / "Library" / "Application Support" / "Harbor" / "engine"
    engine.mkdir(parents=True)
    (home / "engine" / "models").rename(engine / "models")
    _write(vault.state_path(user), json.dumps({"schema_version": 1, "state": "active", "mountpoint": str(home),
                                               "engine": str(engine), "models_only": True}))
    assert vault.engine_dir(home / "engine", user) == home / "engine"
    return engine


def test_with_only_the_models_outside_the_log_and_cache_inside_the_vault_go(world, vault_models_outside):
    home, user, engine = world["home"], world["user"], vault_models_outside
    result = R.erase_home(home, user)
    assert not (home / "engine" / "engine.log").exists() and not (home / "engine" / "engine.log.1").exists()
    assert result["removed"].count("engine/engine.log") == 1 and result["failed"] == []
    out = R.erase_engine_caches(home, user, "c0ffee12")
    assert not (home / "engine" / "base" / "cache").exists() and not (home / "engine" / "base" / "logs").exists()
    assert out["failed"] == [] and set(out["removed"]) == {"engine/base/cache", "engine/base/logs"}
    assert (engine / "models" / "Jundot" / "gemma-4-E4B-it-oQ4e-mtp" / "model.safetensors").read_text() == "weights"
    assert (home / "engine" / "base" / "settings.json").exists()


def test_a_vault_turned_on_before_the_engine_had_a_folder_resets_inside_it(world, monkeypatch):
    """A record naming no folder outside means the app's own one, which may not exist:
    the log and cache inside the vault go, and nothing is reported stuck."""
    from service import vault
    monkeypatch.delenv("HARBOR_HOME", raising=False)
    monkeypatch.setattr(R, "_engine_running", lambda home: False)
    home, user = world["home"], world["user"]
    _write(vault.state_path(user), json.dumps({"schema_version": 1, "state": "active", "mountpoint": str(home)}))
    assert vault.outside_engine_dir(user) == user / "Library" / "Application Support" / "Harbor" / "engine"
    result = R.erase_home(home, user)
    assert not (home / "engine" / "engine.log").exists() and not (home / "engine" / "engine.log.1").exists()
    assert result["failed"] == [] and result.get("stuck", []) == []
    out = R.erase_engine_caches(home, user, "c0ffee12")
    assert out["failed"] == [] and set(out["removed"]) == {"engine/base/cache", "engine/base/logs"}
    assert (home / "engine" / "models" / "Jundot" / "gemma-4-E4B-it-oQ4e-mtp" / "model.safetensors").read_text() == "weights"


def test_a_mac_not_yet_moved_in_loses_the_log_and_cache_in_both_places(world, vault_engine):
    """Mid-move: the copy inside the vault is in use and the older layout outside
    still waits to be deleted. A reset erases both and says nothing is left."""
    home, user, engine = world["home"], world["user"], vault_engine
    _write(home / "engine" / "engine.log", "request text inside")
    _write(home / "engine" / "base" / "cache" / "kv-0002.safetensors", "prompt cache inside")
    _write(home / "engine" / "base" / "logs" / "server.log", "request text inside")
    _marker(home, phase="first-pass")
    doc = R.resume_pending(home, user)
    assert doc["phase"] == "erased" and doc["problems"] == [] and doc["engine_cache"]
    for folder in (engine, home / "engine"):
        for gone in ("engine.log", "engine.log.1", "base/cache", "base/logs"):
            assert not (folder / gone).exists(), folder / gone
    assert (engine / "models" / "Jundot" / "gemma-4-E4B-it-oQ4e-mtp" / "model.safetensors").read_text() == "weights"
    assert (engine / "base" / "settings.json").exists()


def test_engine_trash_in_either_place_is_collected(world, vault_engine):
    home, user, engine = world["home"], world["user"], vault_engine
    doc = _marker(home, phase="first-pass", attempts=1, full_pass=True, engine_cache=False, in_progress=True)
    outside_trash = engine / "base" / (R.TRASH_PREFIX + doc["id"] + "-cache")
    (engine / "base" / "cache").rename(outside_trash)
    inside_trash = home / "engine" / (R.TRASH_PREFIX + doc["id"] + "-engine.log")
    _write(inside_trash, "request text")
    doc = R.resume_pending(home, user)
    assert not outside_trash.exists() and not inside_trash.exists()
    assert doc["phase"] == "erased" and doc["pending"] == [] and doc["problems"] == []


def test_engine_trash_still_stuck_in_one_place_stays_pending(world, vault_models_outside, monkeypatch):
    home, user = world["home"], world["user"]
    doc = _marker(home, phase="first-pass", attempts=1, in_progress=True, full_pass=True, engine_cache=True)
    trash = R.TRASH_PREFIX + doc["id"] + "-cache"
    _write(home / "engine" / "base" / trash / "kv.safetensors", "prompt cache")
    real_remove = R._remove

    def remove(path, device=None):
        if path.name == trash:
            raise PermissionError("no")
        real_remove(path, device)

    monkeypatch.setattr(R, "_remove", remove)
    doc = R.resume_pending(home, user)
    assert doc["pending"] == ["engine/base/" + trash]


def test_a_linked_folder_outside_holding_only_models_is_not_reported(world, vault_models_outside):
    """The person moved the models to another disk behind a link: there is no log or cache
    there to erase, so nothing is reported stuck, and the vault's own are erased."""
    home, user, engine = world["home"], world["user"], vault_models_outside
    elsewhere = world["outside"] / "models-disk"
    engine.rename(elsewhere)
    engine.symlink_to(elsewhere, target_is_directory=True)
    result = R.erase_home(home, user, engine_caches=True, trash_id="c0ffee12")
    assert result["failed"] == [] and result["stuck"] == []
    for gone in ("engine.log", "engine.log.1", "base/cache", "base/logs"):
        assert not (home / "engine" / gone).exists(), gone
    assert (elsewhere / "models" / "Jundot" / "gemma-4-E4B-it-oQ4e-mtp" / "model.safetensors").read_text() == "weights"


def test_trash_inside_the_vault_goes_while_the_folder_outside_cant_be_reached(world, vault_engine):
    """An older layout outside behind a link can't be reached safely, so its trash is never
    called gone; the trash inside the vault is still deleted."""
    home, user, engine = world["home"], world["user"], vault_engine
    elsewhere = world["outside"] / "engine"
    engine.rename(elsewhere)
    engine.symlink_to(elsewhere, target_is_directory=True)
    trash = R.TRASH_PREFIX + "c0ffee12" + "-engine.log"
    _write(home / "engine" / trash, "request text")
    _write(elsewhere / trash, "request text")
    out = R.retry_trash(home, user, ["engine/" + trash], "c0ffee12")
    assert not (home / "engine" / trash).exists()
    assert (elsewhere / trash).read_text() == "request text", "never followed"
    assert out["pending"] == ["engine/" + trash]


def test_an_engine_running_from_either_place_keeps_its_cache(world, monkeypatch):
    import service.paths
    from service import vault
    home, user = world["home"], world["user"]
    engine = user / "Library" / "Application Support" / "Harbor" / "engine"
    engine.mkdir(parents=True)
    monkeypatch.delenv("HARBOR_HOME", raising=False)
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setattr(service.paths, "MOE_DIR", home)
    _write(vault.state_path(user), json.dumps({"schema_version": 1, "state": "active", "mountpoint": str(home),
                                               "engine": str(engine)}))
    (engine / "engine.pid").write_text(str(os.getpid()))
    monkeypatch.setattr(R, "_command_of", lambda pid: f"python serve --base-path {engine / 'base'}")
    assert R._engine_running(home) is True, "an older layout's engine, still outside"
    (engine / "engine.pid").unlink()
    assert R._engine_running(home) is False
    (home / "engine" / "engine.pid").write_text(str(os.getpid()))
    monkeypatch.setattr(R, "_command_of", lambda pid: f"python serve --base-path {home / 'engine' / 'base'}")
    assert R._engine_running(home) is True, "the engine inside the vault"


def test_engine_trash_left_by_a_killed_pass_is_collected(world):
    """N2: a pass killed after moving engine entries to the trash, before recording them."""
    home, user = world["home"], world["user"]
    doc = _marker(home, phase="first-pass", attempts=1, in_progress=True)
    prefix = R.TRASH_PREFIX + doc["id"] + "-"
    _write(home / "engine" / (prefix + "engine.log"), "request text")
    _write(home / "engine" / "base" / (prefix + "cache") / "kv.safetensors", "prompt cache")
    _write(home / "engine" / "base" / (R.TRASH_PREFIX + "otherreset-cache") / "x", "not this reset's")
    doc = R.resume_pending(home, user)
    assert doc["phase"] == "erased" and doc["pending"] == [] and doc["problems"] == []
    assert not (home / "engine" / (prefix + "engine.log")).exists()
    assert not (home / "engine" / "base" / (prefix + "cache")).exists()
    assert (home / "engine" / "base" / (R.TRASH_PREFIX + "otherreset-cache") / "x").exists()
    assert (home / MODEL).read_text() == "weights"


def test_engine_trash_that_still_will_not_delete_is_kept_pending(world, monkeypatch):
    home, user = world["home"], world["user"]
    doc = _marker(home, phase="first-pass", attempts=1, in_progress=True)
    trash = R.TRASH_PREFIX + doc["id"] + "-cache"
    _write(home / "engine" / "base" / trash / "kv.safetensors", "prompt cache")
    real_remove = R._remove

    def remove(path, device=None):
        if path.name == trash:
            raise PermissionError("no")
        real_remove(path, device)

    monkeypatch.setattr(R, "_remove", remove)
    doc = R.resume_pending(home, user)
    assert doc["pending"] == ["engine/base/" + trash] and doc["phase"] == "first-pass"


def test_a_sidecar_that_cannot_move_keeps_its_database_beside_it(world, monkeypatch):
    """N3: never a fresh database beside an old write-ahead log."""
    home, user = world["home"], world["user"]
    _marker(home, phase="first-pass")
    real_remove, real_rename = R._remove, os.rename

    def remove(path, device=None):
        if path.name == "assistant.db-wal":
            raise PermissionError("no")
        real_remove(path, device)

    def rename(src, dst):
        if Path(src).name == "assistant.db-wal":
            raise PermissionError("no")
        real_rename(src, dst)

    monkeypatch.setattr(R, "_remove", remove)
    monkeypatch.setattr(R.os, "rename", rename)
    doc = R.resume_pending(home, user)
    assert (home / "assistant.db").exists() and (home / "assistant.db-wal").exists()
    assert not any(R.display_name(p).startswith("assistant.db") for p in doc["pending"])
    assert "Couldn't delete: assistant.db, assistant.db-wal" in doc["problems"]
    assert not (home / "sessions.db").exists(), "other databases still go"


def test_a_config_that_cannot_be_trimmed_says_trim(world, monkeypatch):
    home, user = world["home"], world["user"]
    _marker(home, phase="first-pass")

    def broken(root):
        raise OSError("no")

    monkeypatch.setattr(R, "_rewrite_config", broken)
    doc = R.resume_pending(home, user)
    assert R.CONFIG_NOT_TRIMMED in doc["problems"]
    assert not any(p.startswith("Couldn't delete") and "config.yaml" in p for p in doc["problems"])
    assert R.cant_delete_lines(["config.yaml", "chats"]) == ["Couldn't delete: chats", "Couldn't trim config.yaml."]


def test_nothing_harbor_runs_inherits_the_launch_nonce(monkeypatch):
    """N6: the shell tool, skill scripts and MCP servers all drop it."""
    from service import identity
    monkeypatch.setenv("HARBOR_LAUNCH_NONCE", "secret-nonce")
    monkeypatch.setenv("SOMETHING_ELSE", "kept")
    env = identity.child_environment()
    assert "HARBOR_LAUNCH_NONCE" not in env and env["SOMETHING_ELSE"] == "kept"
    root = Path(__file__).resolve().parents[1]
    builtin = (root / "service" / "tools" / "builtin.py").read_text()
    assert "timeout=120, cwd=str(Path.home()), env=child_environment())" in builtin
    skills = (root / "service" / "skills" / "tools.py").read_text()
    assert 'env={**skill_environment(), "HARBOR_SKILL_DIR": str(skill_dir),' in skills
    assert "**os.environ" not in skills


def test_the_shell_tool_child_does_not_see_the_nonce(monkeypatch):
    from service.safety import policy
    from service.tools import builtin
    monkeypatch.setenv("HARBOR_LAUNCH_NONCE", "secret-nonce")
    monkeypatch.setattr(policy, "decide", lambda *a, **k: type("D", (), {"tier": policy.Tier.ALLOW,
                                                                         "shell_argv": None, "reason": ""})())
    out = builtin.run_shell("echo nonce=${HARBOR_LAUNCH_NONCE:-absent}")
    assert "nonce=absent" in str(out)


def test_the_app_knows_the_refusal_status():
    source = (Path(__file__).resolve().parents[1] / "app" / "Sources" / "HarborApp" / "BackendManager.swift").read_text()
    assert f"static let resetUnfinishedStatus: Int32 = {R.REFUSED_EXIT}" in source


def test_engine_trash_from_a_killed_cache_only_pass_is_collected(world):
    """A cache-only pass (the engine ran during the first pass) killed after moving
    base/cache to the trash: the next pass deletes that trash too."""
    home, user = world["home"], world["user"]
    doc = _marker(home, phase="first-pass", attempts=1, full_pass=True, engine_cache=False, in_progress=True)
    trash = home / "engine" / "base" / (R.TRASH_PREFIX + doc["id"] + "-cache")
    (home / "engine" / "base" / "cache").rename(trash)       # moved, then the pass was killed
    _write(home / "assistant.db", "a chat after the first pass")
    doc = R.resume_pending(home, user)
    assert not trash.exists()
    assert doc["phase"] == "erased" and doc["pending"] == [] and doc["engine_cache"]
    assert (home / "assistant.db").read_text() == "a chat after the first pass"


def test_engine_trash_is_collected_even_while_the_engine_runs(world, monkeypatch):
    home, user = world["home"], world["user"]
    doc = _marker(home, phase="first-pass", attempts=1, full_pass=True, engine_cache=False)
    trash = home / "engine" / "base" / (R.TRASH_PREFIX + doc["id"] + "-cache")
    _write(trash / "kv.safetensors", "prompt-derived state")
    monkeypatch.setattr(R, "_engine_running", lambda home: True)
    R.resume_pending(home, user)
    assert not trash.exists() and (home / "engine" / "base" / "cache").exists()


def test_run_applescript_does_not_pass_the_nonce():
    source = (Path(__file__).resolve().parents[1] / "service" / "tools" / "automation_tools.py").read_text()
    assert 'timeout=_TIMEOUT, env=child_environment())' in source


def test_the_marker_json_rules_match_the_app():
    with pytest.raises(ValueError):
        R.parse_marker_json(b'{"a": 1, "a": 1}')
    with pytest.raises(ValueError):
        R.parse_marker_json(b'["\\udfff"]')
    assert R.parse_marker_json(b'["\\ud83d\\ude00"]') == ["\U0001F600"]
    with pytest.raises(ValueError):
        R.parse_marker_json(b'\xef\xbb\xbf{"version": 1, "id": "a", "phase": "erased"}')
    source = (Path(__file__).resolve().parents[1] / "app" / "Sources" / "HarborApp" / "ResetHarbor.swift").read_text()
    assert f"static let maxAttempts = {R.MAX_ATTEMPTS}" in source


@pytest.mark.parametrize("depth", [600, 1_000, 10_000, 32_000])
def test_a_deeply_nested_marker_file_is_ignored_not_a_crash(world, depth):
    """The service reads it at every start: refused cleanly, never RecursionError."""
    home, user = world["home"], world["user"]
    text = '{"version": 1, "id": "c0ffee12", "phase": "first-pass", "later": ' + "[" * depth + "]" * depth + "}"
    (home / R.MARKER).write_text(text)
    assert isinstance(R.read_marker(home), R.InvalidMarker)
    assert R.resume_pending(home, user) is None and (home / "sessions.db").exists()


def test_a_deep_document_never_recurses_in_the_surrogate_walk():
    deep = []
    for _ in range(50_000):
        deep = [deep]
    assert R._has_lone_surrogate(deep) is False
    assert R._has_lone_surrogate([[["ok", "\ud800"]]]) is True


def test_the_depth_and_number_limits_match_the_app():
    source = (Path(__file__).resolve().parents[1] / "app" / "Sources" / "HarborApp" / "ResetHarbor.swift").read_text()
    assert f"static let maxDepth = {R.MAX_JSON_DEPTH}" in source
    assert f"static let maxIntegerDigits = {R.MAX_INTEGER_DIGITS}" in source


def test_unrecorded_engine_trash_is_reported_at_the_attempt_limit(world):
    home, user = world["home"], world["user"]
    doc = _marker(home, phase="first-pass", attempts=R.MAX_ATTEMPTS, full_pass=True, engine_cache=True,
                  in_progress=True)
    _write(home / "engine" / "base" / (R.TRASH_PREFIX + doc["id"] + "-cache") / "kv", "prompt-derived")
    doc = R.resume_pending(home, user)
    assert doc["phase"] == "erased"
    assert doc["pending"] == ["engine/base/" + R.TRASH_PREFIX + doc["id"] + "-cache"]
    assert "Couldn't delete: engine/base/cache" in doc["problems"]


def test_the_restart_pass_empties_the_backend_log_outside_the_home(world, monkeypatch, tmp_path):
    """FLOW-11: the app's backend log (the service's own stdout, in the temporary folder)
    is emptied in place and its older copy removed; any other stdout is left alone."""
    logs = tmp_path / "tmp"
    logs.mkdir()
    log, older, other = logs / R.BACKEND_LOG, logs / (R.BACKEND_LOG + ".1"), logs / "other.log"
    for path in (log, older, other):
        path.write_text("erased Google account data\n")
    fd = os.open(log, os.O_WRONLY)
    try:
        os.lseek(fd, 0, os.SEEK_END)
        R._clear_backend_log(fd)
        os.write(fd, b"after\n")
    finally:
        os.close(fd)
    assert log.read_text() == "after\n" and not older.exists()
    older.write_text("kept\n")
    fd = os.open(other, os.O_WRONLY)
    try:
        R._clear_backend_log(fd)
    finally:
        os.close(fd)
    assert other.read_text() == "erased Google account data\n" and older.exists()
    # The whole-home restart pass is what calls it.
    called = []
    monkeypatch.setattr(R, "_clear_backend_log", lambda *a: called.append(a))
    _marker(world["home"])
    assert R.resume_pending(world["home"], world["user"])["phase"] == "erased"
    assert called == [()]
