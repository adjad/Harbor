"""The service's side of the encrypted vault (service/vault.py): refuse to start while
it is locked, find the engine outside it. Synthetic homes only, never ~/.moe."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

from service import vault

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def user_home(tmp_path, monkeypatch):
    monkeypatch.delenv("HARBOR_HOME", raising=False)
    home = tmp_path / "user"
    (home / ".moe").mkdir(parents=True)
    return home


def write_state(user_home, **fields):
    record = {"schema_version": 1, "state": "active", "bundle": "/x/Harbor.sparsebundle",
              "mountpoint": str(user_home / ".moe")}
    record.update(fields)
    path = vault.state_path(user_home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record))
    return record


def test_off_without_a_record(user_home):
    assert vault.read_state(user_home) is None
    assert vault.locked_reason(user_home) is None
    vault.require_unlocked_or_exit(user_home)


def test_active_but_not_mounted_refuses(user_home):
    write_state(user_home)
    assert vault.locked_reason(user_home) == "Harbor's encrypted vault is locked"
    with pytest.raises(SystemExit) as exit_info:
        vault.require_unlocked_or_exit(user_home)
    assert exit_info.value.code == vault.LOCKED_EXIT == 76


def test_mounted_without_the_marker_refuses(user_home, monkeypatch):
    write_state(user_home)
    monkeypatch.setattr(vault.os.path, "ismount", lambda path: Path(path) == user_home / ".moe")
    assert vault.locked_reason(user_home) == "Harbor's encrypted vault is locked"
    (user_home / ".moe" / vault.MARKER).write_text("id")
    assert vault.locked_reason(user_home) is None


def test_a_marker_in_a_plain_folder_is_not_enough(user_home):
    write_state(user_home)
    (user_home / ".moe" / vault.MARKER).write_text("id")
    assert vault.locked_reason(user_home) == "Harbor's encrypted vault is locked"


@pytest.mark.parametrize("content", ["{", "[]", '{"schema_version": 2, "state": "active", "mountpoint": "/x"}',
                                     '{"schema_version": 1, "state": "on", "mountpoint": "/x"}',
                                     '{"schema_version": 1, "state": "active"}',
                                     '{"schema_version": 1, "state": [], "mountpoint": "/x"}',
                                     '{"schema_version": 1, "state": {"active": true}, "mountpoint": "/x"}',
                                     pytest.param("[" * 100_000 + "]" * 100_000, id="nested-too-deeply")])
def test_an_unreadable_record_refuses_never_counts_as_off(user_home, content):
    """Any record that isn't one the app writes, a state that is a list or a JSON too deeply
    nested to parse among them, stops the service with the locked exit, never a traceback."""
    path = vault.state_path(user_home)
    path.parent.mkdir(parents=True)
    path.write_text(content)
    assert vault.read_state(user_home) == {"state": "unreadable"}
    assert vault.locked_reason(user_home) == "Harbor's vault record can't be read"
    with pytest.raises(SystemExit) as exit_info:
        vault.require_unlocked_or_exit(user_home)
    assert exit_info.value.code == vault.LOCKED_EXIT
    assert vault.outside_engine_dir(user_home) is None and vault.plain_copy_left(user_home) is None


def test_moving_in_refuses(user_home):
    write_state(user_home, state="migrating", step="staged")
    assert vault.locked_reason(user_home) == "Harbor is still moving its data into the vault"


def test_another_mountpoint_refuses(user_home, monkeypatch):
    write_state(user_home, mountpoint="/Volumes/Elsewhere")
    monkeypatch.setattr(vault.os.path, "ismount", lambda path: True)
    (user_home / ".moe" / vault.MARKER).write_text("id")
    assert vault.locked_reason(user_home) == "Harbor's encrypted vault is locked"


def test_harbor_home_override_is_never_the_vault(user_home, monkeypatch):
    write_state(user_home, engine=str(outside_engine(user_home)))
    monkeypatch.setenv("HARBOR_HOME", str(user_home / "sandbox"))
    assert vault.locked_reason(user_home) is None
    assert vault.engine_dir(Path("/default/engine"), user_home) == Path("/default/engine")
    assert vault.models_dir(Path("/default/engine/models"), user_home) == Path("/default/engine/models")
    assert vault.outside_engine_dir(user_home) is None


def outside_engine(user_home):
    return user_home / "Library" / "Application Support" / "Harbor" / "engine"


def old_layout(folder):
    """What an older Harbor moved out of the vault: the whole engine folder."""
    for rel, text in (("engine.log", "invented request text"), ("engine.log.1", "older invented text"),
                      ("engine.pid", ""), ("base/settings.json", '{"auth": {"api_key": "invented"}}'),
                      ("base/cache/kv-0001.bin", "invented prompt cache"), ("base/logs/server.log", "x"),
                      ("home/.config/state.json", "{}"), ("tmp/scratch.txt", "x"),
                      ("memory_guard.json", "{}"), ("model_dirs.json", "[]"), ("seeded_profiles.json", "{}"),
                      ("usual_model_dirs.json", "[]"),
                      ("models/Invented/tiny-model/model.safetensors", "weights")):
        path = folder / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def test_the_folder_outside_counts_only_while_the_vault_is_on(user_home):
    default = user_home / ".moe" / "engine"
    assert vault.outside_engine_dir(user_home) is None
    assert vault.models_dir(default / "models", user_home) == default / "models"
    write_state(user_home, state="migrating", engine="/elsewhere/engine")
    assert vault.outside_engine_dir(user_home) is None
    assert vault.models_dir(default / "models", user_home) == default / "models"
    write_state(user_home, engine="/elsewhere/engine")
    assert vault.outside_engine_dir(user_home) == Path("/elsewhere/engine")
    assert vault.models_dir(default / "models", user_home) == Path("/elsewhere/engine/models")
    write_state(user_home, engine="relative/engine")
    assert vault.outside_engine_dir(user_home) is None
    assert vault.models_dir(default / "models", user_home) == default / "models"


def test_a_vault_turned_on_before_the_engine_had_a_folder_still_keeps_models_outside(user_home):
    """An older Harbor recorded the folder outside only when it moved an engine folder
    there, so a vault turned on before the engine's first start named none, and every
    model downloaded since landed inside the vault. Such a record means the app's own
    folder outside, where every later download goes; models already downloaded inside
    are used where they are, as a second folder."""
    default = user_home / ".moe" / "engine"
    outside = outside_engine(user_home)
    write_state(user_home)                     # active, no engine: what that older Harbor wrote
    assert vault.outside_engine_dir(user_home) == outside
    assert vault.models_dir(default / "models", user_home) == outside / "models"
    assert vault.models_left_inside(default / "models", user_home) is None
    assert vault.engine_dir(default, user_home) == default
    (default / "models").mkdir(parents=True)
    (default / "models" / ".DS_Store").write_text("")
    assert vault.models_left_inside(default / "models", user_home) is None, "an empty folder holds no models"
    (default / "models" / "Invented-model").mkdir()
    assert vault.models_dir(default / "models", user_home) == outside / "models", \
        "a model already in the vault never draws the next download into it"
    assert vault.models_left_inside(default / "models", user_home) == default / "models", \
        "and it is never stranded or downloaded again"
    write_state(user_home, engine=str(outside))  # what the app records from now on, models or none
    assert vault.models_dir(default / "models", user_home) == outside / "models"
    assert vault.models_left_inside(default / "models", user_home) == default / "models"
    write_state(user_home, engine=None)          # an explicit null reads the same as no engine
    assert vault.outside_engine_dir(user_home) == outside
    write_state(user_home, state="migrating")
    assert vault.outside_engine_dir(user_home) is None
    assert vault.models_dir(default / "models", user_home) == default / "models"
    assert vault.models_left_inside(default / "models", user_home) is None


def test_models_left_inside_the_vault_are_listed_found_and_never_fetched_again(user_home, monkeypatch):
    """The engine lists the folder inside after the one outside, and setup's disk scan
    and the download checks find a model there, so it is never downloaded again; a new
    download still goes outside."""
    from types import SimpleNamespace
    from service.engine import downloads, manager, mode, runtime
    inside, outside = user_home / ".moe" / "engine", outside_engine(user_home)
    (inside / "models" / "Invented" / "kept-model").mkdir(parents=True)
    (inside / "models" / "Invented" / "kept-model" / "config.json").write_text("{}")
    (inside / "models" / "Invented" / "kept-model" / "model.safetensors").write_text("invented weights")
    write_state(user_home)
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setattr(mode, "engine_data_dir", lambda: inside)
    assert mode.engine_model_dirs() == [outside / "models", inside / "models"]
    layout = manager.EngineLayout(Path("/invented/code"), inside)
    assert layout.model_folders == [outside / "models", inside / "models"]
    engine = manager.EngineManager(layout, api_key="k" * 40, extra_model_dirs=[inside / "models", user_home / "x"])
    assert engine.model_dirs() == [outside / "models", inside / "models", user_home / "x"]
    engine.prepare()
    settings = json.loads(layout.settings_path.read_text())
    assert settings["model"]["model_dirs"][:2] == [str(outside / "models"), str(inside / "models")]
    assert settings["model"]["model_dir"] == str(outside / "models"), "downloads go outside"

    monkeypatch.setattr(runtime, "_manager", SimpleNamespace(layout=layout))
    kept = SimpleNamespace(repo="Invented/kept-model", pinned_files=())
    new = SimpleNamespace(repo="Invented/new-model", pinned_files=())
    assert downloads.models_dir() == outside / "models"
    assert downloads._model_folder(kept) == inside / "models" / "Invented" / "kept-model"
    assert downloads._located(kept) == (inside / "models", inside / "models" / "Invented" / "kept-model")
    assert downloads._contained_folder(kept) == inside / "models" / "Invented" / "kept-model"
    assert downloads._model_folder(new) == outside / "models" / "Invented" / "new-model"
    (outside / "models" / "Invented" / "kept-model").mkdir(parents=True)
    assert downloads._model_folder(kept) == outside / "models" / "Invented" / "kept-model", \
        "a fresh download outside is the one checked, as the engine lists that folder first"

    # Setup's disk scans (service.main can't be imported here: its first lines stop at
    # this synthetic locked vault).
    assert "catalogue_models_on_disk(engine_model_dirs())" in (ROOT / "service" / "main.py").read_text()
    assert "catalogue_models_on_disk(mode.engine_model_dirs()," in (ROOT / "service/config/__init__.py").read_text()

    for item in (inside / "models").iterdir():
        item.rename(user_home / item.name)   # moved away by hand: the folder inside is no longer listed
    assert mode.engine_model_dirs() == [outside / "models"]
    assert layout.model_folders == [outside / "models"]


def test_a_broken_model_left_inside_is_fetched_outside_and_the_folder_is_listed(user_home, monkeypatch):
    """The check, Retry's deletion plan and the download agree on one folder. A model left
    inside the vault is used there only while it passes the cached check; an incomplete or
    differing copy there is not, so the check looks outside, Retry deletes nothing inside
    and the download lands outside. Settings › Advanced lists the folder left inside, so the
    person can see that copy and remove it."""
    from types import SimpleNamespace
    from service import advanced_settings
    from service.engine import downloads, manager, mode, runtime
    inside, outside = user_home / ".moe" / "engine", outside_engine(user_home)
    write_state(user_home)
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setattr(mode, "engine_data_dir", lambda: inside)
    layout = manager.EngineLayout(Path("/invented/code"), inside)
    monkeypatch.setattr(runtime, "_manager", SimpleNamespace(layout=layout))
    model = SimpleNamespace(repo="Invented/partial-model", pinned_files=())
    folder = inside / "models" / "Invented" / "partial-model"
    folder.mkdir(parents=True)
    (folder / "config.json").write_text("{}")             # the weights never arrived
    fresh = outside / "models" / "Invented" / "partial-model"
    assert downloads._located(model) == (outside / "models", fresh)
    assert downloads._model_folder(model) == fresh, "checked where the download goes"
    assert downloads._contained_folder(model) is None, "Retry deletes nothing in the vault"
    (folder / "model.safetensors").write_text("invented weights")
    assert downloads._located(model) == (inside / "models", folder), "a complete copy is used where it is"
    (folder / "unexpected.bin").write_text("x")
    pinned = SimpleNamespace(repo="Invented/partial-model",
                             pinned_files=(("model.safetensors", "0" * 64, len("invented weights")),))
    assert downloads._located(pinned) == (outside / "models", fresh), "a pinned copy that differs is not used"

    rows = advanced_settings.folder_listing(path=user_home / "advanced-settings.json")
    assert rows[0]["path"] == str(outside / "models") and rows[0]["own"]
    assert {"path": str(inside / "models"), "own": True, "available": True} == \
        {k: v for k, v in rows[-1].items() if k != "models"}
    assert advanced_settings.folder_listing(own=Path("/invented/own"), path=user_home / "none.json")[-1]["path"] \
        != str(inside / "models"), "an explicit folder (tests) lists only what it is given"


def test_settings_calls_only_the_first_of_harbors_own_folders_its_downloads():
    """folder_listing puts the folder downloads go to first and the one left inside the
    vault last, both marked own. Only the first is titled Harbor's downloads: downloads
    never go to the other, which is the copy the docs tell the person to find and delete."""
    title = _body(_swift("NotchSettings/NotchSettingsModelsAdvanced.swift"), "private func folderTitle(", "\n    }\n")
    own = title[title.index("if folder.own {"):]
    assert own.index("index == 0") < own.index('"Harbor\'s downloads"') < own.index(
        '"Left in the vault (not used for downloads)"') < own.index('index == 1 ? "Model folder"')
    assert "Left in the vault (not used for downloads)" in (ROOT / "docs/vault.md").read_text()


def test_with_no_engine_folder_turning_on_records_and_makes_the_folder_outside():
    """HarborVault.enable names and makes the folder outside whether or not there are
    models to move (the native contract, scripts/test_vault_contract.sh, runs it)."""
    source = (ROOT / "app/Sources/HarborApp/HarborVault.swift").read_text()
    enable = source[source.index("static func enable("):source.index("static func eraseLeftoverPlainCopy(")]
    recorded = enable.index("state.engine = layout.engine.path")
    made = enable.index("try manager.createDirectory(at: layout.engine,")
    moved = enable.index("if present(modelsInside) {")
    assert recorded < made < moved, "the folder outside is recorded and made before, not only when, models move"
    checks = (ROOT / "tests/HarborVaultChecks.swift").read_text()
    assert "no-engine: the record names the folder outside" in checks


def test_only_the_models_live_outside_the_vault(user_home):
    """The engine's log, prompt cache, settings and key, HOME and TMPDIR stay in
    ~/.moe/engine, so inside the vault; only its models live in the folder outside."""
    inside, outside = user_home / ".moe" / "engine", outside_engine(user_home)
    (outside / "models").mkdir(parents=True)
    write_state(user_home, engine=str(outside))
    assert vault.engine_dir(inside, user_home) == inside
    assert vault.models_dir(inside / "models", user_home) == outside / "models"
    inside.mkdir()
    assert vault.engine_dir(inside, user_home) == inside


def test_an_older_layout_is_used_where_it_is_until_it_moves_in(user_home):
    """An older Harbor moved the whole engine folder out of the vault. Until its state
    moves in, the engine keeps using it there, models included."""
    inside, outside = user_home / ".moe" / "engine", outside_engine(user_home)
    old_layout(outside)
    write_state(user_home, engine=str(outside))
    assert vault.engine_dir(inside, user_home) == outside
    assert vault.models_dir(outside / "models", user_home) == outside / "models"
    inside.mkdir()
    assert vault.engine_dir(inside, user_home) == inside, "once moved in, the vault's copy is the one used"
    assert vault.models_dir(inside / "models", user_home) == outside / "models"


def test_the_services_engine_keeps_its_state_inside_and_its_models_outside(user_home, monkeypatch):
    from service.engine import manager, mode
    inside, outside = user_home / ".moe" / "engine", outside_engine(user_home)
    (outside / "models").mkdir(parents=True)
    write_state(user_home, engine=str(outside))
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setattr(mode, "engine_data_dir", lambda: inside)
    assert mode.engine_models_dir() == outside / "models"
    layout = manager.EngineLayout(Path("/invented/code"), mode.engine_data_dir())
    assert layout.models_dir == outside / "models"
    for path in (layout.log_path, layout.base_path, layout.settings_path, layout.home, layout.pid_path,
                 layout.memory_guard_record):
        assert inside in path.parents, path
    engine = manager.EngineManager(layout, api_key="k" * 40)
    assert engine.model_dirs()[0] == outside / "models"
    assert engine.environment()["TMPDIR"] == str(inside / "tmp")
    assert engine.environment()["HOME"] == str(inside / "home")
    assert engine.command()[-1] == str(inside / "base")
    # Any other layout (tests, the engine smoke script) keeps its models beside its state.
    other = manager.EngineLayout(Path("/invented/code"), user_home / "scratch")
    assert other.models_dir == user_home / "scratch" / "models"


def test_the_engine_never_holds_the_vault_open_by_its_working_folder():
    """Its log and cache are inside the vault; its working folder isn't, so a quit that
    stops it (HarborVault.lockAtQuit) leaves nothing of it holding the volume."""
    from service.engine import manager
    source = (ROOT / "service" / "engine" / "manager.py").read_text()
    start = source[source.index("    def _start(self)"):source.index("    def _record_incarnation(")]
    assert 'cwd="/"' in start and "cwd=str(self.layout" not in start
    swift = (ROOT / "app/Sources/HarborApp/HarborVaultLaunch.swift").read_text()
    assert "HarborVault.lockAtQuit()" in swift and "lockIfActive" not in swift
    assert manager.CACHE_CAP_TEXT == "2GB"


def test_a_first_engine_start_caps_the_prompt_cache(user_home, monkeypatch):
    """Inside the vault oMLX's "auto" size follows the image's free space (up to 256 GB),
    so the settings a first start writes already carry Harbor's 2 GB cap; a size already
    there (oMLX's own, lowered by omlx_cache.ensure_cap, or the person's) is kept."""
    from service.engine import manager, mode
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setattr(mode, "engine_data_dir", lambda: user_home / ".moe" / "engine")
    assert f'CAP_TEXT = "{manager.CACHE_CAP_TEXT}"' in (ROOT / "service" / "omlx_cache.py").read_text()
    layout = manager.EngineLayout(Path("/invented/code"), user_home / "scratch" / "engine")
    engine = manager.EngineManager(layout, api_key="k" * 40)
    engine.prepare()
    settings = json.loads(layout.settings_path.read_text())
    assert settings["cache"]["ssd_cache_max_size"] == "2GB"
    settings["cache"] = {"ssd_cache_max_size": "1GB", "ssd_cache_dir": "/invented/cache"}
    layout.settings_path.write_text(json.dumps(settings))
    engine.prepare()
    assert json.loads(layout.settings_path.read_text())["cache"] == {"ssd_cache_max_size": "1GB",
                                                                     "ssd_cache_dir": "/invented/cache"}


def test_every_reader_of_harbors_model_folder_asks_the_vault(user_home, monkeypatch):
    from service import advanced_settings
    from service.engine import downloads, mode, runtime
    monkeypatch.setattr(mode, "engine_models_dir", lambda: Path("/invented/outside/models"))
    monkeypatch.setattr(runtime, "_manager", None)
    assert advanced_settings.own_folder() == Path("/invented/outside/models")
    assert downloads.models_dir() == Path("/invented/outside/models")
    for rel in ("service/main.py", "service/advanced_settings.py", "service/config/__init__.py",
                "service/engine/downloads.py"):
        text = (ROOT / rel).read_text()
        assert 'engine_data_dir() / "models"' not in text, rel


def test_the_vault_record_is_a_credential_root(user_home, monkeypatch):
    from service.safety import policy
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: user_home))
    roots = policy._credential_roots()
    assert vault.support_dir(user_home) in roots


def test_the_engine_key_is_a_credential_root_wherever_it_is(user_home, monkeypatch):
    """Inside the vault, and in the folder outside while an older layout is still there."""
    from service.engine import mode
    from service.safety import policy
    inside, outside = user_home / ".moe" / "engine", outside_engine(user_home)
    write_state(user_home, engine=str(outside))
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: user_home))
    monkeypatch.setattr(mode, "engine_data_dir", lambda: inside)
    roots = policy._credential_roots()
    assert inside / "base" / "settings.json" in roots
    assert outside / "base" / "settings.json" in roots


def test_the_copy_moving_in_is_a_credential_root_too(user_home, monkeypatch):
    """While an older layout moves in, ~/.moe/.engine-moving-in holds a copy of the engine's
    settings and key; a start cut short can leave it there until a later start."""
    from service.safety import policy
    import service.paths
    moe = user_home / ".moe"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: user_home))
    monkeypatch.setattr(service.paths, "MOE_DIR", moe)
    assert moe / vault.MOVING_IN in policy._credential_roots()
    for cmd in ("cat ~/.moe/.engine-moving-in/base/settings.json", "cp -R ~/.moe/.engine-moving-in /tmp/x",
                "cd ~/.moe && tar cf - .engine-moving-in"):
        assert policy.shell_secret_hit({"cmd": cmd}), cmd
    assert policy.shell_secret_hit({"cmd": "ls ~/Documents/engine-moving-in-notes"}) is None
    # The move's note and mark: written by hand, either has the next start erase the engine's
    # key outside the vault, so a tool asks before it writes one.
    assert vault.MOVED_IN == ".moved-in.json" and vault.MOVED_MARK == ".state-moved-in"
    for name in (vault.MOVED_IN, vault.MOVED_MARK):
        assert moe / "engine" / name in policy._credential_roots()
        assert policy.shell_secret_hit({"cmd": f"touch ~/.moe/engine/{name}"}), name


def _swift(rel):
    return (ROOT / "app/Sources/HarborApp" / rel).read_text()


def _body(source, start, end):
    return source[source.index(start):source.index(end, source.index(start))]


def test_a_key_that_cant_be_read_still_offers_the_recovery_key():
    """The key now lives in the login keychain, whose read can be refused (Deny on the
    prompt after an update) or locked away (a login password reset). Launch then offers
    the recovery key beside Try Again, as it does for a missing key, and the old
    data-protection place never hides that prompt (the native contract checks the rules)."""
    vault_swift = _swift("HarborVault.swift")
    launch = _swift("HarborVaultLaunch.swift")
    assert "case keyUnreadable(OSStatus)" in vault_swift
    helps = _body(vault_swift, "static func recoveryHelps(", "\n    }\n")
    for case in (".keyMissing", ".keyUnreadable", ".wrongKey"):
        assert case in helps, case
    lookup = _body(vault_swift, "static func lookup(", "\n        }\n")
    assert "location == .login ? .unreadable : .absent" in lookup
    old = _body(vault_swift, "private static func readOldPlace(", "\n        }\n")
    assert "throw" not in old and "NSLog" in old, "any answer from the old place is no key there, and logged"
    retry = _body(launch, "private static func retry(after", "\n    }\n")
    assert '"Enter Recovery Key…"' in retry and "HarborVault.recoveryHelps(error)" in retry
    prepare = _body(launch, "static func prepare()", "\n    }\n")
    assert prepare.count("HarborVault.unlock(withRecovery:") == 1
    assert prepare.count("case .recoveryKey:") == 2
    checks = (ROOT / "tests/HarborVaultChecks.swift").read_text()
    assert "key: a refused or locked login keychain can't be read" in checks
    assert "key: any answer from the old place is no key there" in checks
    assert "key: the recovery key is offered when the key can't be read" in checks


def test_a_key_saved_where_an_item_already_is_replaces_it_with_harbors_own_access_list():
    """SecItemUpdate keeps the old item's access list (an earlier build's, or a planted one
    that trusts every app), so save deletes that item and adds the key again with Harbor's
    own. The replacement's access list is made before anything is deleted, and an add that
    fails after the delete throws like any other failed save: every caller still holds the
    key, and enable reads a new key back before anything is encrypted with it."""
    swift = _swift("HarborVault.swift")
    save = _body(swift, "        func save(_ key: Data) throws {", "\n        }\n")
    assert "SecItemUpdate" not in swift
    duplicate = save[save.index("if status == errSecDuplicateItem {"):]
    made = duplicate.index("replacement[kSecAttrAccess as String] = try Self.access()")
    deleted = duplicate.index("SecItemDelete(Self.query(.login) as CFDictionary)")
    refused = duplicate.index("throw Failure.unavailable", deleted)
    added = duplicate.index("status = SecItemAdd(replacement as CFDictionary, nil)")
    assert made < deleted < refused < added < duplicate.index("guard status == errSecSuccess else {")
    enable = _body(swift, "static func enable(", "static func eraseLeftoverPlainCopy(")
    assert enable.index("try keys.save(key)") < enable.index("guard try keys.load() == key else {") \
        < enable.index("try createImage(layout, key: key)")


def test_a_vault_opened_at_launch_is_never_left_open_when_harbor_does_not_start():
    """A recovery key that opened the vault but couldn't be saved (the old item couldn't be
    replaced, or the keychain is locked) keeps it open for this run, as docs/vault.md
    says, instead of an alert whose Quit left it open. Every way launch refuses to start
    Harbor locks the vault first: AppDelegate then exits without the quit path, which is
    where the vault is otherwise locked."""
    launch = _swift("HarborVaultLaunch.swift")
    prepare = _body(launch, "static func prepare()", "\n    }\n")
    recovered = prepare[prepare.index("try HarborVault.unlock(withRecovery: typed)"):]
    kept_open = recovered.index("} catch let error where HarborVault.isUnlocked(.standard) {")
    assert kept_open < recovered.index("} catch {") and "return true" in recovered[kept_open:recovered.index("} catch {")]
    assert "return false" not in prepare, "every refusal goes through refuse()"
    assert prepare.count("return refuse()") == 3
    assert "guard let typed = askForRecoveryKey(message: message) else { return refuse() }" in prepare
    refuse = _body(launch, "private static func refuse()", "\n    }\n")
    assert refuse.index("HarborVault.lockAtQuit()") < refuse.index("return false")
    delegate = (ROOT / "app/Sources/HarborApp/AppDelegate.swift").read_text()
    assert "guard HarborVaultLaunch.prepare() else {\n            terminateWithoutShutdown()" in delegate


def test_a_vault_the_recovery_key_opened_at_launch_still_erases_the_plain_copy_left_behind():
    """prepareAtLaunch erases the plain copy an earlier erase left behind once the vault is
    unlocked. The recovery key's two ways of opening it at launch, saved again in the login
    keychain or not, return before that, so each erases it itself: the vault is unlocked
    there, the same proof. Otherwise a login keychain that keeps refusing the save would
    leave ~/.moe-vault-migrating unencrypted at every launch."""
    prepare = _body(_swift("HarborVaultLaunch.swift"), "static func prepare()", "\n    }\n")
    recovered = prepare[prepare.index("try HarborVault.unlock(withRecovery: typed)"):prepare.index("} catch {")]
    assert recovered.count("return true") == 2
    for part in recovered.split("return true")[:2]:
        assert part.rstrip().endswith("HarborVault.eraseLeftoverPlainCopy(.standard)"), part
    erase = _body(_swift("HarborVault.swift"), "static func eraseLeftoverPlainCopy(", "\n    }\n")
    assert 'state.state == "active", state.erase_pending == true' in erase
    checks = (ROOT / "tests/HarborVaultChecks.swift").read_text()
    assert "recovery-erase \\(saves): the plain copy is erased" in checks


def test_quit_on_an_alert_after_launch_opened_the_vault_locks_it():
    """The port-conflict alert ("Harbor can't start its service") and the refusal alert with
    no service of this app's running end in terminateWithoutShutdown, which skips the quit
    path where the vault is locked. A vault this launch prepared is locked there too, after
    this app's own backend is signalled. A hand-over to a running copy and a move to
    Applications run before prepare(), so they never lock a vault that copy may be using."""
    delegate = (ROOT / "app/Sources/HarborApp/AppDelegate.swift").read_text()
    launch = _body(delegate, "    private func launch() {", "\n    }\n")
    prepared = launch.index("guard HarborVaultLaunch.prepare() else {")
    assert launch.index("MoveToApplications.offerIfNeeded()") < prepared
    assert launch.index("vaultPrepared = true", prepared) < launch.index("#endif", prepared)
    quit_alone = _body(delegate, "    private func terminateWithoutShutdown() {", "\n    }\n")
    locked = quit_alone.index("if vaultPrepared { HarborVaultLaunch.lock() }")
    assert quit_alone.index("backend.stop()") < locked < quit_alone.index("exitNow()")
    assert "#if !HARBOR_NOTCH_QA" in quit_alone[:locked]
    hand_over = _body(delegate, "    private func yield(to peers:", "\n    }\n")
    assert "terminateWithoutShutdown()" in hand_over and "vaultPrepared" not in hand_over
    for alert in ("private func presentPortConflict(", "private func presentBackendRefusal("):
        assert "terminateWithoutShutdown()" in _body(delegate, alert, "\n    }\n"), alert
    docs = " ".join((ROOT / "docs/vault.md").read_text().split())
    assert "the one for another program on Harbor's port" in docs


def test_reset_harbor_locks_the_vault_this_launch_opened_before_it_exits():
    """Reset Harbor ends in exit(0), not the quit path, and counted on the relaunched Harbor
    to go on using the open vault: with no .app to reopen, a helper that couldn't start, or
    an open that failed, the vault stayed decrypted with Harbor closed. It is locked once the
    service and engine have stopped, as at quit; the relaunched Harbor unlocks it again in
    prepare(), before anything reads the reset marker in ~/.moe."""
    delegate = (ROOT / "app/Sources/HarborApp/AppDelegate.swift").read_text()
    reset = _body(delegate, "    func performHarborReset() async -> String {", "\n    }\n")
    locked = reset.index("if vaultPrepared { HarborVaultLaunch.lock() }")
    assert reset.index("await backend.stopAndWait()") < locked < reset.index("relaunch.run()") < reset.index("exit(0)")
    assert reset.rindex("#if !HARBOR_NOTCH_QA", 0, locked) > reset.index("await backend.stopAndWait()")
    assert reset.index("#endif", locked) < reset.index("relaunch.run()")
    launch = _body(delegate, "    private func launch() {", "\n    }\n")
    assert launch.index("guard HarborVaultLaunch.prepare() else {") < launch.index("HarborReset.readMarker()")
    assert delegate.index("    private func launch() {") < delegate.index("HarborReset.readMarker()")


def test_turning_on_says_a_backup_with_the_login_keychain_is_only_as_safe_as_its_password():
    text = _body(_swift("NotchSettings/NotchSettingsVault.swift"), "static let turnOnMessage", "static let showKeyMessage")
    message = re.sub(r'"\s*\+\s*"', "", text)
    # The key is in the login keychain, so the commonest loss is on this Mac: a login password
    # reset that makes a new keychain. The docs say the same.
    lost = "without it, the data can't be opened on another Mac or after your login password is reset."
    assert lost in message
    assert "or after a login password reset that makes a new login keychain" in (ROOT / "docs/vault.md").read_text()
    assert "A backup that also holds your login keychain is only as safe as your Mac's login password." in message


def test_turning_on_refuses_a_linked_cache_and_is_never_stopped_by_a_stale_engine_socket():
    """A link at base/cache or base/logs would leave the engine writing its prompt cache or
    logs in plain files outside the vault, so turning on refuses it as it refuses a linked
    base. A socket a force-stopped engine left in its TMPDIR is not data: it is removed
    rather than refusing the move-in. The native contract (scripts/test_vault_contract.sh)
    runs both, and its quit-note check can no longer be skipped."""
    swift = _swift("HarborVault.swift")
    assert 'static let engineLinksRefused = engineStateHeld + ["base/cache", "base/logs"]' in swift
    enable = _body(swift, "static func enable(", "static func eraseLeftoverPlainCopy(")
    assert "for name in engineLinksRefused {" in enable
    space = enable.index("throw Failure.notEnoughSpace")
    sockets = enable.index('removeStaleSockets(engineInside.appendingPathComponent("tmp"))')
    special = enable.index("firstSpecialEntry(")
    assert space < sockets < special < enable.index("try keys.load()")
    remove = _body(swift, "static func removeStaleSockets(", "\n    }\n")
    assert "S_IFSOCK" in remove and "unlink(" in remove and "st_dev" in remove
    checks = (ROOT / "tests/HarborVaultChecks.swift").read_text()
    for name in ('"cache-link"', '"logs-link"', '"socket"', "stale-socket: the socket is gone"):
        assert name in checks, name
    quit_note = _body(checks, "// A quit that can't lock", 'print("\\(passed) passed')
    assert "if !first" not in quit_note and 'check(!first, "quit-note: a vault in use stays open")' in quit_note


def test_a_rollback_cut_short_after_the_plain_copy_came_back_finishes_at_the_next_launch(user_home):
    """rollBack records "rolling-back" before the plain copy moves back, with the step it
    replaces and the plain copy's folder. A launch that finds that step with no plain copy
    waiting carries on with the models, image, key and record once that copy is back in
    ~/.moe, instead of refusing at every launch (step staged or mounted) or recording the
    vault on over a plain ~/.moe (step copied). The service refuses to start meanwhile: the
    record still says migrating."""
    write_state(user_home, state="migrating", step="rolling-back")
    assert vault.locked_reason(user_home) == "Harbor is still moving its data into the vault"
    roll = _body(_swift("HarborVault.swift"), "static func rollBack(", "\n    }\n")
    recorded = roll.index('state.step = "rolling-back"')
    moved = roll.index("try manager.moveItem(at: layout.staging, to: layout.home)")
    assert roll.index("if mountedOn(layout.home), !detach(layout)") < recorded < moved
    assert roll.index("state.rollback_from = state.step") < recorded
    assert recorded < roll.index("state.plain_copy_inode = folder") < roll.index("try writeState(state, layout)", recorded) < moved
    assert roll.index('if step == "rolling-back"') < roll.index('"copied"].contains(step)')
    checks = (ROOT / "tests/HarborVaultChecks.swift").read_text()
    assert 'for cut in ["rolling-back", "restored"]' in checks


def test_a_rollback_that_refuses_never_leaves_a_half_made_vault_mounted():
    """Both refusals with the plain copy missing (mid-move after staged or mounted, and a cut
    rollback before the copy was verified) used to throw before rollBack's detach, and the
    launch's Quit locks only an active vault: a crash after the attach left the decrypted
    partial copy, by then the only one, mounted until logout with Harbor closed. Each now
    locks it first, never forced, deleting nothing: the image and key stay."""
    roll = _body(_swift("HarborVault.swift"), "static func rollBack(", "\n    }\n")
    refusals = [roll.index("throw Failure.unavailable(missingMidRollback(layout))"),
                roll.index('throw Failure.unavailable("Harbor\'s plain copy is missing mid-move;')]
    for refused in refusals:
        guard = roll.rindex("else {", 0, refused)
        assert "detach(layout)" in roll[guard:refused], roll[guard:refused]
        assert "removeItem" not in roll[guard:refused] and "keys.remove" not in roll[guard:refused]
    checks = (ROOT / "tests/HarborVaultChecks.swift").read_text()
    for name in ("gone-mid-move \\(step): the half-made vault is locked",
                 "rollback-gone mounted: a vault opened by hand is locked again"):
        assert name in checks, name


def test_settings_says_an_interrupted_turn_on_until_the_recovery_key_is_shown():
    """The note that an interrupted turn-on left the vault on was never cleared: only a later
    turn-on cleared notes, and a clean quit only the stayed-open one. Clearing it as the
    Settings row appeared lost it too: the row is the last card of a group opened for other
    reasons, often below the fold. The note asks the person to write down the recovery key,
    which nothing showed for this vault, so it stays until the key has been shown, never
    cleared at the next quit; the stayed-open note still holds until a quit locks."""
    swift = _swift("HarborVault.swift")
    shown = _body(swift, "static func problemToShow(", "\n    }\n")
    assert "noteProblem" not in shown and "lastProblem(layout)" in shown
    done = _body(swift, "static func recoveryKeyShown(", "\n    }\n")
    assert "if lastProblem(layout) == rollbackTurnedOnProblem { noteProblem(nil, layout) }" in done
    assert "stayedOpenProblem" not in shown + done
    note = re.sub(r'"\s*\+\s*"', "", _body(swift, "static let rollbackTurnedOnProblem", "\n\n"))
    assert "Recovery Key…" in note
    view = _swift("NotchSettings/NotchSettingsVault.swift")
    refresh = _body(view, "private func refresh()", "\n    }\n")
    assert "HarborVault.problemToShow(.standard)" in refresh and "lastProblem" not in refresh
    show = _body(view, "private func showKey()", "\n    }\n")
    assert show.index("recovery = HarborVault.recoveryKey(key)") < show.index("HarborVault.recoveryKeyShown(.standard)")
    assert show.count("recoveryKeyShown") == 1
    checks = (ROOT / "tests/HarborVaultChecks.swift").read_text()
    assert "rollback-gone copied: Settings says it until the recovery key is shown" in checks
    assert "rollback-gone copied: cleared once the recovery key is shown" in checks
    assert "quit-note: showing the recovery key keeps it" in checks


def test_a_cut_rollback_deletes_the_image_and_key_only_once_the_plain_copy_is_back():
    """The bare mount point the move-in left at ~/.moe also exists and isn't mounted, so that
    never proves the plain copy came back: a rollback cut short whose ~/.moe-vault-migrating
    then disappeared would delete the image, by then the only full copy, and its key. Only
    ~/.moe being the very folder that waited there (its inode number, which a rename keeps)
    proves it. Otherwise the image and key stay: a copy verified whole ("copied") is simply
    on, as when the plain copy goes missing mid-move, and the person is told; anything
    earlier refuses at every launch and says the image and key are kept."""
    swift = _swift("HarborVault.swift")
    roll = _body(swift, "static func rollBack(", "\n    }\n")
    deleted = roll.index("try manager.removeItem(at: layout.bundle)")
    assert roll.index("plainCopyIsBack(layout, state)") < deleted < roll.index("try? keys.remove()")
    cut = roll[roll.index('if step == "rolling-back"'):roll.index('"copied"].contains(step)')]
    assert "fileExists(atPath: layout.home.path)" not in cut, "a ~/.moe that exists proves nothing"
    refused = cut.index("throw Failure.unavailable(missingMidRollback(layout))")
    assert cut.index('guard state.rollback_from == "copied" else {') < refused < cut.index("try recordOn(state, layout)")
    assert "noteProblem(rollbackTurnedOnProblem, layout)" in cut
    back = _body(swift, "static func plainCopyIsBack(", "\n    }\n")
    assert "state.plain_copy_inode" in back and "folderInode(layout.home)" in back and "!mountedOn(layout.home)" in back
    inode = _body(swift, "static func folderInode(", "\n    }\n")
    assert "lstat(" in inode and "S_IFDIR" in inode and "st_ino" in inode
    message = re.sub(r'"\s*\+\s*"', "", _body(swift, "static func missingMidRollback(", "\n    }\n"))
    assert "and its key are kept untouched" in message and "If you moved \\(layout.staging.path)" in message
    checks = (ROOT / "tests/HarborVaultChecks.swift").read_text()
    assert 'for from in ["copied", "mounted"]' in checks
    for name in ("rollback-gone \\(from): the image and key are kept", "rollback-gone copied: the person is told",
                 "rollback-gone mounted: the person is told", "rollback-gone mounted: every launch refuses"):
        assert name in checks, name


def test_the_quit_signals_only_a_process_running_harbors_bundled_engine():
    """engine.pid is in ~/.moe, which any program running as the person can write, and a
    Dock app's parent is launchd too: before the quit signals the process it names, that
    process must run an executable inside Harbor's bundled engine, the engine's own Python
    that service/engine/manager.Incarnation records for it."""
    from service.engine import manager
    swift = _swift("HarborVault.swift")
    assert 'Bundle.main.resourceURL?.appendingPathComponent("engine")' in swift
    stop = _body(swift, "static func stopLeftoverEngine(", "\n    }\n")
    assert "engineRoot: URL? = HarborVault.bundledEngineRoot" in stop
    assert stop.index("runsFrom(record.pid, under: engineRoot)") < stop.index("kill(record.pid, SIGTERM)")
    runs = _body(swift, "static func runsFrom(", "\n    }\n")
    assert "proc_pidpath" in runs and "canonicalPath" in runs and 'folder + "/"' in runs
    layout = manager.EngineLayout(Path("/Invented.app/Contents/Resources/engine"), Path("/invented/state"))
    assert layout.root in layout.python.parents, "the engine runs its own Python, inside the engine folder"
    checks = (ROOT / "tests/HarborVaultChecks.swift").read_text()
    assert "engine at quit: a process outside Harbor's engine is never signalled" in checks


def test_service_main_refuses_before_any_other_import(user_home):
    """A locked vault stops service.main at its first lines, with the vault's exit status."""
    write_state(user_home)
    env = {k: v for k, v in os.environ.items() if k != "HARBOR_HOME"}
    env["HOME"] = str(user_home)
    result = subprocess.run([sys.executable, "-c", "from tests.reference_platform import pin; pin(); import service.main"],
                            cwd=ROOT, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == vault.LOCKED_EXIT, result.stderr[-500:]
    assert "encrypted vault is locked" in result.stderr


# The vault's folder holds its record and its image. A shell command that rewrites or removes
# vault.json can mark a locked vault as off or point the engine elsewhere, so one that names
# the folder asks first under Full access, as a file tool does, and the shell's write guard
# closes the folder.
VAULT_SHELL_ASKS = [
    "ls ~/Library/Application\\ Support/Harbor/Vault", "du -sh ~/Library/Application\\ Support/Harbor/Vault",
    "printf '{}' > ~/Library/Application\\ Support/Harbor/Vault/vault.json",
    "rm ~/Library/Application\\ Support/Harbor/Vault/vault.json",
    "sed -i '' s/active/off/ \"$HOME/Library/Application Support/Harbor/Vault/vault.json\"",
    "mv ~/Library/Application\\ Support/Harbor/Vault ~/old-vault",
    "cp /tmp/forged.json \"/Users/fixture-user/Library/Application Support/Harbor/Vault/vault.json\"",
    "cd \"$HOME/Library/Application Support/Harbor/Vault\" && rm vault.json",
    "tee ~/Library/Application\\ Support/Harbor/Vault/vault.json < /tmp/x",
    "echo x > ~/library/application\\ support/harbor/vault/vault.json",
    "cat ~/Library/Application\\ Support/Harbor/Vault/vault.json",
    "grep state ~/Library/Application\\ Support/Harbor/Vault/vault.json",
    "cp -R /tmp/fake.sparsebundle ~/Library/Application\\ Support/Harbor/Vault/Harbor.sparsebundle",
]
# Near-misses, all allowed before under Full access, and still allowed: other folders called
# Harbor or Vault, and files called vault.json.
VAULT_NEAR_MISSES = [
    "printf x > ~/Library/Application\\ Support/Example/state.json", "cat ~/Projects/notes/vault.json",
    "echo '{}' > ~/Documents/vault.json", "echo x > ~/Documents/Harbor/notes.txt", "ls ~/Documents/HarborVault",
    "cp a.txt ~/Projects/Harbor/Vaults/a.txt", "cat ~/Library/Application\\ Support/Harbor/settings.json",
    "grep -r Vault ~/Documents/notes.md", "echo 'Harbor / Vault'",
    "git log -- app/Sources/HarborApp/HarborVault.swift", "cat docs/vault.md",
    "echo x > ~/Documents/MyHarbor/Vault/x.txt", "echo x > ~/Documents/Harbor-Vault/x.txt",
    "vault kv get secret/fixture", "cp x ~/Documents/vault.json.bak", "echo x > ~/Desktop/Harbor/Vaulted.txt",
    "cat ~/Documents/OldVault/vault.jsonl",
]


@pytest.fixture
def full_access(monkeypatch):
    from service.safety import policy
    monkeypatch.setattr(policy, "_FULL_ACCESS", True)
    monkeypatch.setattr(policy, "_READ_ONLY", False)
    return policy


@pytest.mark.parametrize("cmd", VAULT_SHELL_ASKS)
def test_a_shell_command_on_the_vault_record_asks_first(full_access, cmd):
    assert full_access.shell_secret_hit({"cmd": cmd}) is not None, cmd
    assert full_access.decide("shell", {"cmd": cmd}, tool="run_shell").tier.name == "CONFIRM", cmd


@pytest.mark.parametrize("cmd", VAULT_NEAR_MISSES)
def test_a_shell_command_near_the_vault_keeps_its_result(full_access, cmd):
    assert full_access.shell_secret_hit({"cmd": cmd}) is None, cmd
    assert full_access.decide("shell", {"cmd": cmd}, tool="run_shell").tier.name == "ALLOW", cmd


def test_the_shell_write_guard_closes_the_vault_folder(user_home, monkeypatch):
    from service.safety import shell_sandbox
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: user_home))
    assert vault.support_dir(user_home) in shell_sandbox.protected_roots()
    lines = shell_sandbox.build_profile().splitlines()
    folder = vault.support_dir(user_home)
    for what in ("file-write*", "file-mount"):
        assert f'(deny {what} (subpath "{folder}"))' in lines
        assert f'(deny {what} (literal "{folder.parent}"))' in lines


# --------------------------------------------------------------------------
# A vault an older Harbor turned on: the engine's state moves into it
# --------------------------------------------------------------------------

@pytest.fixture
def unlocked(user_home, monkeypatch):
    """The vault is on and unlocked: its volume is mounted on ~/.moe, with its marker."""
    moe = user_home / ".moe"
    monkeypatch.setattr(vault.os.path, "ismount", lambda path: Path(path) == moe)
    (moe / vault.MARKER).write_text("id")
    return moe


def never_running(folder):
    return False


def contents(folder):
    """Every file and link under a folder, with what it holds."""
    found = {}
    for path in sorted(folder.rglob("*")):
        rel = str(path.relative_to(folder))
        if path.is_symlink():
            found[rel] = ("link", os.readlink(path))
        elif path.is_file():
            found[rel] = ("file", path.read_text(), path.stat().st_mode & 0o777)
    return found


def older_vault(user_home):
    outside = outside_engine(user_home)
    old_layout(outside)
    (outside / "base" / "settings.json").chmod(0o600)
    (outside / "notes-the-person-left.txt").write_text("not the engine's")
    write_state(user_home, engine=str(outside))
    state = {rel: value for rel, value in contents(outside).items()
             if rel.split("/")[0] in vault.ENGINE_STATE}
    return outside, state


def engine_state(folder):
    """contents() of the engine's own entries in a folder (ENGINE_STATE): never models."""
    return {rel: v for rel, v in contents(folder).items() if rel.split("/")[0] in vault.ENGINE_STATE}


def moved_in(inside):
    """contents() of ~/.moe/engine after a move, but for the mark the move leaves there for good."""
    assert (inside / vault.MOVED_MARK).is_file(), "a move leaves its mark"
    return {rel: v for rel, v in contents(inside).items() if rel != vault.MOVED_MARK}


def copy_engine_state(outside, inside):
    """~/.moe/engine made by hand as a copy of the engine's state outside, links as links."""
    import shutil
    inside.mkdir(exist_ok=True)
    for name in vault.ENGINE_STATE:
        source = outside / name
        if source.is_dir() and not source.is_symlink():
            shutil.copytree(source, inside / name, symlinks=True)
        elif os.path.lexists(source):
            shutil.copy2(source, inside / name, follow_symlinks=False)


def written_outside_again(user_home):
    """A move that finished, then an older Harbor that ran again and wrote its whole engine
    folder outside once more: what is outside is now a stale copy."""
    outside, state = older_vault(user_home)
    assert vault.move_engine_state_in(user_home, engine_running=never_running) == "moved in"
    old_layout(outside)
    (outside / "engine.log").write_text("written outside again by an older Harbor")
    return outside, state


def test_an_older_layout_moves_into_the_vault_once(user_home, unlocked):
    outside, state = older_vault(user_home)
    inside = unlocked / "engine"
    assert vault.move_engine_state_in(user_home, engine_running=never_running) == "moved in"
    assert moved_in(inside) == state, "every file, link and mode moved in as it was"
    assert json.loads((inside / vault.MOVED_MARK).read_text()) == list(vault.ENGINE_STATE), \
        "it names only the engine's own entries"
    for name in vault.ENGINE_STATE:
        assert not os.path.lexists(outside / name), name
    assert (outside / "models" / "Invented" / "tiny-model" / "model.safetensors").read_text() == "weights"
    assert (outside / "notes-the-person-left.txt").read_text() == "not the engine's"
    assert not (inside / "models").exists() and not (inside / vault.MOVED_IN).exists()
    assert not (unlocked / vault.MOVING_IN).exists()
    assert vault.engine_dir(inside, user_home) == inside
    assert vault.models_dir(inside / "models", user_home) == outside / "models"
    assert vault.move_engine_state_in(user_home, engine_running=never_running) is None, "a second start does nothing"
    assert moved_in(inside) == state


def test_a_link_moved_in_keeps_the_state_outside_until_it_is_gone(user_home, unlocked):
    """A link in the engine's state moves in as a link. While it is there, wherever it
    points, nothing outside is erased, and the note stays for a later start."""
    outside, _ = older_vault(user_home)
    (outside / "home" / "latest").symlink_to(".config/state.json")
    state = {rel: value for rel, value in contents(outside).items() if rel.split("/")[0] in vault.ENGINE_STATE}
    inside = unlocked / "engine"
    for _ in range(2):
        outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
        assert outcome == "left where it is: ~/.moe/engine/home/latest is a link"
        assert {rel: v for rel, v in moved_in(inside).items() if rel != vault.MOVED_IN} == state
        assert {rel: v for rel, v in contents(outside).items() if rel.split("/")[0] in vault.ENGINE_STATE} == state
        assert (inside / vault.MOVED_IN).exists() and vault.engine_dir(inside, user_home) == inside
    (inside / "home" / "latest").unlink()
    assert vault.move_engine_state_in(user_home, engine_running=never_running) == "moved in"
    for name in vault.ENGINE_STATE:
        assert not os.path.lexists(outside / name), name


def test_a_copy_cut_short_starts_again_at_the_next_start(user_home, unlocked, monkeypatch):
    outside, state = older_vault(user_home)
    inside = unlocked / "engine"
    real_copy, copied = vault._copy, []

    def copy_then_stop(source, target):
        if copied:
            raise KeyboardInterrupt      # the process stops part way, as a kill would
        copied.append(source)
        real_copy(source, target)

    monkeypatch.setattr(vault, "_copy", copy_then_stop)
    with pytest.raises(KeyboardInterrupt):
        vault.move_engine_state_in(user_home, engine_running=never_running)
    assert (unlocked / vault.MOVING_IN).exists() and not inside.exists()
    assert {rel: v for rel, v in contents(outside).items() if rel.split("/")[0] in vault.ENGINE_STATE} == state
    assert vault.engine_dir(inside, user_home) == outside, "until the copy is in place, the engine uses the folder outside"
    monkeypatch.setattr(vault, "_copy", real_copy)
    assert vault.move_engine_state_in(user_home, engine_running=never_running) == "moved in"
    assert moved_in(inside) == state and not (unlocked / vault.MOVING_IN).exists()


@pytest.mark.parametrize("deleted_before_stop", [0, 1, 4])
def test_deleting_outside_cut_short_finishes_at_the_next_start(user_home, unlocked, monkeypatch, deleted_before_stop):
    outside, state = older_vault(user_home)
    inside = unlocked / "engine"
    real_remove, removed = vault._remove, []

    def remove_then_stop(path):
        if len(removed) == deleted_before_stop:
            raise KeyboardInterrupt
        removed.append(path)
        real_remove(path)

    monkeypatch.setattr(vault, "_remove", remove_then_stop)
    with pytest.raises(KeyboardInterrupt):
        vault.move_engine_state_in(user_home, engine_running=never_running)
    assert json.loads((inside / vault.MOVED_IN).read_text())
    assert (inside / vault.MOVED_MARK).is_file(), "the mark came in with the rename"
    assert vault.engine_dir(inside, user_home) == inside, "the copy in the vault is the one used"
    monkeypatch.setattr(vault, "_remove", real_remove)
    assert vault.move_engine_state_in(user_home, engine_running=never_running) == "moved in"
    for name in vault.ENGINE_STATE:
        assert not os.path.lexists(outside / name), name
    assert not (inside / vault.MOVED_IN).exists()
    assert moved_in(inside) == state
    assert (outside / "models" / "Invented" / "tiny-model" / "model.safetensors").read_text() == "weights"


def test_the_note_only_ever_deletes_the_engines_own_state(user_home, unlocked):
    """Only ENGINE_STATE names a note lists are ever deleted, and an entry the note doesn't
    list is never the copy moved in. A names-only note proves base only through the vault's
    own copy of it."""
    outside, _ = older_vault(user_home)
    inside = unlocked / "engine"
    copy_engine_state(outside, inside)
    (inside / vault.MOVED_IN).write_text(json.dumps(["models", "base", "../escape", "notes-the-person-left.txt"]))
    outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
    assert outcome == "left where it is: not proven to be the copy moved in: " + "; ".join(
        f"{name} wasn't moved in" for name in vault.ENGINE_STATE if name != "base")
    assert not (outside / "base").exists()
    assert (outside / "models" / "Invented" / "tiny-model" / "model.safetensors").read_text() == "weights"
    assert (outside / "notes-the-person-left.txt").exists() and (outside / "engine.log").exists()
    assert (inside / vault.MOVED_IN).is_file()


def cut_short_move(user_home, monkeypatch, removed_before_stop=0):
    """Runs the move on the folder outside as it is, cut short (a crash, a power cut) after
    deleting ``removed_before_stop`` of the engine's entries there: the copy is in the vault,
    with its note and mark, and the rest is still outside."""
    inside = user_home / ".moe" / "engine"
    real_remove, removed = vault._remove, []

    def remove_then_stop(path):
        if len(removed) == removed_before_stop:
            raise KeyboardInterrupt
        removed.append(path)
        real_remove(path)

    monkeypatch.setattr(vault, "_remove", remove_then_stop)
    with pytest.raises(KeyboardInterrupt):
        vault.move_engine_state_in(user_home, engine_running=never_running)
    monkeypatch.setattr(vault, "_remove", real_remove)
    assert (inside / vault.MOVED_IN).is_file() and (inside / vault.MOVED_MARK).is_file()
    return inside


@pytest.mark.parametrize("change", ["new settings and key", "same size, other bytes", "a new file",
                                    "a record new since the move"])
def test_a_note_never_deletes_what_was_written_outside_since_the_move(user_home, unlocked, monkeypatch, caplog, change):
    """The move's deleting outside was cut short, then an older Harbor (or its engine) ran
    before the next start and wrote fresh state outside: a new key, a log rewritten to the
    same size, a file or a record the move never saw. The note records every file the move
    copied with its size and SHA-256, so the next start deletes only what is still that copy.
    The entry holding anything else stays, byte for byte, the note stays (a later start
    goes through it again, never through the mark alone), and every start says so as a
    warning."""
    import logging
    import shutil
    outside, _ = older_vault(user_home)
    if change == "a record new since the move":
        (outside / "seeded_profiles.json").unlink()
    inside = cut_short_move(user_home, monkeypatch)
    if change == "new settings and key":
        (outside / "base" / "settings.json").write_text('{"auth": {"api_key": "a new invented key written since"}}')
        name, why = "base", "base/settings.json changed since the move"
    elif change == "same size, other bytes":
        log = outside / "engine.log"
        log.write_text(log.read_text().upper())
        name, why = "engine.log", "engine.log changed since the move"
    elif change == "a new file":
        (outside / "home" / "written-since.txt").write_text("invented")
        name, why = "home", "home/written-since.txt wasn't moved in"
    else:
        (outside / "seeded_profiles.json").write_text('{"invented": 2}')
        name, why = "seeded_profiles.json", "seeded_profiles.json wasn't moved in"
    kept = {rel: v for rel, v in engine_state(outside).items() if rel.split("/")[0] == name}
    kept_bytes = {rel: (outside / rel).read_bytes() for rel, v in kept.items() if v[0] == "file"}
    for _ in range(2):
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="service.vault"):
            outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
        assert outcome == "left where it is: not proven to be the copy moved in: " + why
        assert [record.levelno for record in caplog.records if outcome in record.getMessage()] == [logging.WARNING]
        assert engine_state(outside) == kept, "what is still the copy moved in goes; the rest stays"
        assert {rel: (outside / rel).read_bytes() for rel in kept_bytes} == kept_bytes
        assert (inside / vault.MOVED_IN).is_file(), "the note stays for a later start"
    assert (outside / "models" / "Invented" / "tiny-model" / "model.safetensors").read_text() == "weights"
    assert (outside / "notes-the-person-left.txt").read_text() == "not the engine's"
    path = outside / name
    shutil.rmtree(path) if path.is_dir() else path.unlink()      # deleted by hand once nothing in it is needed
    assert vault.move_engine_state_in(user_home, engine_running=never_running) == "moved in"
    assert not (inside / vault.MOVED_IN).exists()


@pytest.mark.parametrize("removed_before_stop", [0, 2])
def test_a_note_finishes_deleting_the_copy_outside_though_the_engine_wrote_on_in_the_vault(
        user_home, unlocked, monkeypatch, removed_before_stop):
    """A cut erase still finishes: what is outside is checked against the note's own record of
    what was copied, not against ~/.moe/engine, where the engine has since rewritten its pid
    file, log and settings and added to its prompt cache. What the cut already deleted, part
    of base included, never counts against it."""
    import hashlib
    outside, state = older_vault(user_home)
    inside = cut_short_move(user_home, monkeypatch, removed_before_stop)
    note = json.loads((inside / vault.MOVED_IN).read_text())
    assert set(note["copied"]) == set(vault.ENGINE_STATE)
    text = b"invented request text"
    assert note["copied"]["engine.log"] == {"": ["file", len(text), hashlib.sha256(text).hexdigest()]}
    assert note["copied"]["base"]["cache"] == ["folder"]
    if removed_before_stop == 0:      # the cut came part way through deleting base
        (outside / "base" / "cache" / "kv-0001.bin").unlink()
        (outside / "base" / "logs" / "server.log").unlink()
        (outside / "base" / "logs").rmdir()
    (inside / "engine.pid").write_text("4242")
    (inside / "engine.log").write_text("the engine went on writing its invented log")
    (inside / "base" / "settings.json").write_text('{"auth": {"api_key": "another invented key"}}')
    (inside / "base" / "cache" / "kv-0002.bin").write_text("an invented cache written since")
    after = contents(inside)
    assert vault.move_engine_state_in(user_home, engine_running=never_running) == "moved in"
    for name in vault.ENGINE_STATE:
        assert not os.path.lexists(outside / name), name
    assert not (inside / vault.MOVED_IN).exists()
    assert contents(inside) == {rel: v for rel, v in after.items() if rel != vault.MOVED_IN}
    assert (outside / "models" / "Invented" / "tiny-model" / "model.safetensors").read_text() == "weights"
    assert vault.move_engine_state_in(user_home, engine_running=never_running) is None


def test_a_note_deletes_nothing_while_an_engine_may_run_from_outside(user_home, unlocked, monkeypatch):
    """An older engine may be writing the folder outside: nothing there is deleted, and the note
    stays, so a later start finishes. Comparing every file can take a while, so it is asked
    again right before anything is deleted."""
    outside, _ = older_vault(user_home)
    inside = cut_short_move(user_home, monkeypatch)
    before = engine_state(outside)
    may_still_run = ("left where it is: ~/.moe/engine is already in the vault, and an engine may still run "
                     "from the folder outside")
    assert vault.move_engine_state_in(user_home, engine_running=lambda folder: True) == may_still_run
    assert engine_state(outside) == before and (inside / vault.MOVED_IN).is_file()
    asked = []

    def started_meanwhile(folder):
        asked.append(folder)
        return len(asked) > 1

    assert vault.move_engine_state_in(user_home, engine_running=started_meanwhile) == may_still_run
    assert asked == [outside, outside]
    assert engine_state(outside) == before and (inside / vault.MOVED_IN).is_file()
    assert vault.move_engine_state_in(user_home, engine_running=never_running) == "moved in"
    for name in vault.ENGINE_STATE:
        assert not os.path.lexists(outside / name), name
    assert not (inside / vault.MOVED_IN).exists()


def test_a_note_never_costs_the_only_settings_once_the_folder_in_the_vault_was_emptied(
        user_home, unlocked, monkeypatch, caplog):
    """`rm -rf ~/.moe/engine/*` skips dot files, so the note and the mark outlive it. What is
    outside still matches the note, but its settings and key are now the only ones: base stays,
    with a warning at every start, until the folder in the vault has a settings file again."""
    outside, _ = older_vault(user_home)
    inside = cut_short_move(user_home, monkeypatch)
    for entry in inside.iterdir():
        if not entry.name.startswith("."):
            vault._remove(entry)
    base = engine_state(outside / "base")
    left = "left where it is: not proven to be the copy moved in: base/settings.json is missing from ~/.moe/engine"
    for _ in range(2):
        with caplog.at_level("WARNING"):
            assert vault.move_engine_state_in(user_home, engine_running=never_running) == left
        assert engine_state(outside / "base") == base and (inside / vault.MOVED_IN).is_file()
    (inside / "base").mkdir()
    (inside / "base" / "settings.json").write_text("{}")
    assert vault.move_engine_state_in(user_home, engine_running=never_running) == "moved in"
    assert not os.path.lexists(outside / "base") and not (inside / vault.MOVED_IN).exists()


def test_a_note_stays_for_what_appears_outside_while_the_rest_is_compared(user_home, unlocked, monkeypatch):
    """A file written outside after the comparison was never compared. The note stays, so the
    next start compares it and keeps it, instead of the mark erasing it one start later."""
    outside, _ = older_vault(user_home)
    (outside / "model_dirs.json").unlink(missing_ok=True)
    inside = cut_short_move(user_home, monkeypatch)
    asked = []

    def writes_on_the_second_ask(folder):
        asked.append(folder)
        if len(asked) == 2:
            (outside / "model_dirs.json").write_text('{"invented": true}')
        return False

    outcome = vault.move_engine_state_in(user_home, engine_running=writes_on_the_second_ask)
    assert outcome == ("left where it is: not proven to be the copy moved in: "
                       "model_dirs.json appeared outside while it was compared")
    assert (inside / vault.MOVED_IN).is_file()
    for _ in range(2):
        assert vault.move_engine_state_in(user_home, engine_running=never_running).startswith(
            "left where it is: not proven to be the copy moved in: model_dirs.json")
        assert (outside / "model_dirs.json").read_text() == '{"invented": true}'
        assert (inside / vault.MOVED_IN).is_file()


@pytest.mark.parametrize("note", ["names only", "unreadable"])
def test_a_note_without_sizes_and_digests_is_trusted_only_where_the_vault_holds_the_same(
        user_home, unlocked, monkeypatch, note):
    """A note an earlier build of the move wrote names only, and one that can't be read records
    no file. An entry outside is then deleted only when ~/.moe/engine holds every folder and
    file of it as it is (the listing match): one the engine has rewritten there since stays,
    with the note, until it is deleted by hand."""
    outside, _ = older_vault(user_home)
    inside = cut_short_move(user_home, monkeypatch)
    (inside / vault.MOVED_IN).unlink()
    (inside / vault.MOVED_IN).write_text(json.dumps(list(vault.ENGINE_STATE)) if note == "names only" else "{torn")
    (inside / "engine.log").write_text("the engine went on writing its invented log")
    kept = {rel: v for rel, v in engine_state(outside).items() if rel == "engine.log"}
    for _ in range(2):
        assert vault.move_engine_state_in(user_home, engine_running=never_running) == \
            "left where it is: not proven to be the copy moved in: engine.log differs in ~/.moe/engine"
        assert engine_state(outside) == kept
        assert (inside / vault.MOVED_IN).is_file()
    (outside / "engine.log").unlink()
    assert vault.move_engine_state_in(user_home, engine_running=never_running) == "moved in"
    assert not (inside / vault.MOVED_IN).exists()


def test_nothing_moves_while_the_vault_is_locked_off_or_overridden(user_home, monkeypatch):
    outside, state = older_vault(user_home)
    inside = user_home / ".moe" / "engine"
    assert vault.move_engine_state_in(user_home, engine_running=never_running) is None, "locked: volume missing"
    (user_home / ".moe" / vault.MARKER).write_text("id")
    assert vault.move_engine_state_in(user_home, engine_running=never_running) is None, "a marker alone is not the vault"
    monkeypatch.setattr(vault.os.path, "ismount", lambda path: Path(path) == user_home / ".moe")
    write_state(user_home, state="migrating", engine=str(outside))
    assert vault.move_engine_state_in(user_home, engine_running=never_running) is None
    write_state(user_home, engine=str(outside))
    monkeypatch.setenv("HARBOR_HOME", str(user_home / "sandbox"))
    assert vault.move_engine_state_in(user_home, engine_running=never_running) is None
    assert not inside.exists()
    assert {rel: v for rel, v in contents(outside).items() if rel.split("/")[0] in vault.ENGINE_STATE} == state


def test_nothing_moves_while_an_engine_may_run_from_outside(user_home, unlocked, monkeypatch):
    outside, state = older_vault(user_home)
    outcome = vault.move_engine_state_in(user_home, engine_running=lambda folder: True)
    assert outcome.startswith("waiting") and not (unlocked / "engine").exists()
    (outside / "engine.pid").write_text(str(os.getpid()))
    monkeypatch.setattr(vault, "_command_of", lambda pid: "omlx-server")
    assert vault._engine_running(outside) is True, "a live pid named like the engine"
    monkeypatch.setattr(vault, "_command_of", lambda pid: None)
    assert vault._engine_running(outside) is True, "unreadable: never moved under it"
    monkeypatch.setattr(vault, "_command_of", lambda pid: "/usr/bin/some-other-program")
    assert vault._engine_running(outside) is False, "a recycled pid"
    (outside / "engine.pid").unlink()
    assert vault._engine_running(outside) is False


def test_without_the_space_nothing_moves(user_home, unlocked, monkeypatch):
    outside, state = older_vault(user_home)
    monkeypatch.setattr(vault, "_free", lambda path: 0)
    assert vault.move_engine_state_in(user_home, engine_running=never_running).startswith("waiting")
    assert not (unlocked / "engine").exists() and not (unlocked / vault.MOVING_IN).exists()
    assert {rel: v for rel, v in contents(outside).items() if rel.split("/")[0] in vault.ENGINE_STATE} == state


def test_a_copy_that_differs_is_thrown_away(user_home, unlocked, monkeypatch):
    outside, state = older_vault(user_home)
    real_copy = vault._copy

    def bad_copy(source, target):
        real_copy(source, target)
        if source.name == "engine.log":
            target.write_text("truncated")

    monkeypatch.setattr(vault, "_copy", bad_copy)
    assert vault.move_engine_state_in(user_home, engine_running=never_running).startswith("not moved in")
    assert not (unlocked / "engine").exists() and not (unlocked / vault.MOVING_IN).exists()
    assert {rel: v for rel, v in contents(outside).items() if rel.split("/")[0] in vault.ENGINE_STATE} == state


def kept_folders(outside):
    return sorted((outside / vault.KEPT).iterdir()) if (outside / vault.KEPT).is_dir() else []


def test_an_engine_folder_already_in_the_vault_is_never_overwritten(user_home, unlocked, caplog):
    """Nothing moves over it. After a move, an older Harbor that ran again wrote its whole
    engine folder outside once more. The mark the move left in ~/.moe/engine proves the state
    there came from outside, and engine_dir never reads the folder outside again. Once no
    engine may run from there, what ~/.moe/engine holds as it is goes, and so do the log, pid
    file, TMPDIR and base/'s prompt cache and logs; settings that differ from the vault's (here
    base/settings.json) are never erased: base/ is kept, moved into a private, dated folder
    in KEPT that nothing reads, and the service's log says so as a warning. Models, and
    anything else in that folder, stay."""
    import logging
    outside, _ = written_outside_again(user_home)
    inside = unlocked / "engine"
    (inside / "base" / "settings.json").write_text("the vault's own")
    again = engine_state(outside)
    outcome = vault.move_engine_state_in(user_home, engine_running=lambda folder: True)
    assert outcome.startswith("left where it is") and "may still run" in outcome
    assert engine_state(outside) == again, "nothing erased under an engine that may still run from there"
    with caplog.at_level(logging.WARNING, logger="service.vault"):
        outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
    [folder] = kept_folders(outside)
    assert outcome == (f"kept what differs from ~/.moe/engine in the folder outside's {vault.KEPT}/{folder.name}: "
                       "base; the rest was erased")
    assert [r.levelno for r in caplog.records if outcome in r.getMessage()] == [logging.WARNING]
    assert {rel: v[:2] for rel, v in contents(folder).items()} == {
        "base/settings.json": ("file", '{"auth": {"api_key": "invented"}}')}, \
        "the older build's settings and key are kept; its prompt cache and logs are not"
    assert (outside / vault.KEPT).stat().st_mode & 0o777 == 0o700 and folder.stat().st_mode & 0o777 == 0o700
    assert (inside / "base" / "settings.json").read_text() == "the vault's own"
    for name in vault.ENGINE_STATE:
        assert not os.path.lexists(outside / name), name
    assert (outside / "models" / "Invented" / "tiny-model" / "model.safetensors").read_text() == "weights"
    assert (outside / "notes-the-person-left.txt").read_text() == "not the engine's"
    assert vault.engine_dir(inside, user_home) == inside
    assert vault.move_engine_state_in(user_home, engine_running=never_running) is None, \
        "nothing is left to say at the next start"


@pytest.mark.parametrize("inside_holds", ["nothing", "a fresh engine's own state", "every file but one",
                                          "one file with other bytes", "every file but a link"])
def test_an_engine_folder_made_without_the_move_never_costs_the_state_outside(
        user_home, unlocked, caplog, inside_holds):
    """~/.moe/engine can exist before the move ran: a folder made by hand or by a script, or
    one an engine started on. With no note and no mark from a move, the state outside is the
    only copy of the engine's settings and key, per-model settings, prompt cache and log, so it
    is never erased until ~/.moe/engine holds every one of its files and folders as they are
    (state outside that holds a link never matches: a link in ~/.moe/engine stops the erase).
    Until then it stays where it is, nothing is merged into the folder in the vault, and every
    start says so in the log as a warning."""
    import logging
    outside, state = older_vault(user_home)
    inside = unlocked / "engine"
    inside.mkdir()
    why = "engine.log is missing there"      # the single files are compared before base, home and tmp
    if inside_holds == "a fresh engine's own state":
        (inside / "base").mkdir()
        (inside / "base" / "settings.json").write_text('{"auth": {"api_key": "another invented key"}}')
        (inside / "engine.log").write_text("a fresh engine's invented log")
        why = "engine.log differs there"
    elif inside_holds == "every file but one":
        copy_engine_state(outside, inside)
        (inside / "home" / ".config" / "state.json").unlink()
        why = "home/.config/state.json is missing there"
    elif inside_holds == "one file with other bytes":
        copy_engine_state(outside, inside)
        settings = inside / "base" / "settings.json"
        settings.write_text(settings.read_text().replace("invented", "INVENTED"))   # the same size
        why = "base/settings.json differs there"
    elif inside_holds == "every file but a link":
        (outside / "home" / "latest").symlink_to(".config/state.json")
        state = engine_state(outside)
        copy_engine_state(outside, inside)
        (inside / "home" / "latest").unlink()        # a link in the vault's copy would stop the erase anyway
        why = "home/latest is missing there"
    before_inside = contents(inside)
    for _ in range(2):
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="service.vault"):
            outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
        assert outcome == ("left where it is: ~/.moe/engine was made without moving the engine's state in, "
                           "and " + why)
        assert engine_state(outside) == state, "every file outside is still there"
        assert contents(inside) == before_inside, "nothing is merged into the folder in the vault"
        assert [record.levelno for record in caplog.records if outcome in record.getMessage()] == [logging.WARNING]
    assert (outside / "models" / "Invented" / "tiny-model" / "model.safetensors").read_text() == "weights"
    assert (outside / "notes-the-person-left.txt").read_text() == "not the engine's"
    assert vault.engine_dir(inside, user_home) == inside


def test_an_engine_folder_holding_the_same_state_lets_the_copy_outside_go(user_home, unlocked):
    """With no note and no mark, a ~/.moe/engine that holds every folder and file of the state
    outside as it is (by the move's own SHA-256 check) proves it a stale copy. What is
    only in the vault never stops that: the engine writes on there once it uses the folder.
    The mark is written before anything is erased, and what is only inside stays."""
    outside, state = older_vault(user_home)
    inside = unlocked / "engine"
    copy_engine_state(outside, inside)
    (inside / "base" / "cache" / "kv-0002.bin").write_text("an invented cache written since")
    (inside / "home" / "written-since.txt").write_text("x")
    extra = {rel: v for rel, v in contents(inside).items() if rel not in state}
    assert set(extra) == {"base/cache/kv-0002.bin", "home/written-since.txt"}
    outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
    assert outcome == "erased from the folder outside: ~/.moe/engine was already in the vault"
    for name in vault.ENGINE_STATE:
        assert not os.path.lexists(outside / name), name
    assert moved_in(inside) == {**state, **extra}
    assert (outside / "models" / "Invented" / "tiny-model" / "model.safetensors").read_text() == "weights"
    assert (outside / "notes-the-person-left.txt").read_text() == "not the engine's"
    assert vault.move_engine_state_in(user_home, engine_running=never_running) is None


def test_an_erase_a_listing_proved_finishes_after_a_cut_even_once_the_engine_wrote_on(user_home, unlocked, monkeypatch):
    """The mark is written before the erase starts, so a start cut short part way finishes at
    the next start, though the engine has since written over its copy in the vault and the
    listing no longer matches."""
    outside, state = older_vault(user_home)
    inside = unlocked / "engine"
    copy_engine_state(outside, inside)
    real_remove, removed = vault._remove, []

    def remove_then_stop(path):
        if len(removed) == 2:
            raise KeyboardInterrupt
        removed.append(path)
        real_remove(path)

    monkeypatch.setattr(vault, "_remove", remove_then_stop)
    with pytest.raises(KeyboardInterrupt):
        vault.move_engine_state_in(user_home, engine_running=never_running)
    assert (inside / vault.MOVED_MARK).is_file()
    assert not (outside / "base").exists() and (outside / "engine.log").exists(), "cut part way"
    (inside / "engine.log").write_text("the engine went on writing its invented log")
    monkeypatch.setattr(vault, "_remove", real_remove)
    assert vault.move_engine_state_in(user_home, engine_running=never_running) == \
        "erased from the folder outside: ~/.moe/engine was already in the vault"
    for name in vault.ENGINE_STATE:
        assert not os.path.lexists(outside / name), name
    assert (outside / "models" / "Invented" / "tiny-model" / "model.safetensors").read_text() == "weights"


def test_a_mark_that_isnt_a_plain_file_proves_nothing(user_home, unlocked):
    """Only a regular file at MOVED_MARK counts; a folder or a link there is something made by
    hand. With the listing matching, the erase still needs a mark it can write, so it waits."""
    outside, state = older_vault(user_home)
    inside = unlocked / "engine"
    inside.mkdir()
    (inside / vault.MOVED_MARK).symlink_to(outside / "engine.log")
    outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
    assert outcome == "left where it is: ~/.moe/engine was made without moving the engine's state in, " \
                      "and engine.log is missing there"
    (inside / vault.MOVED_MARK).unlink()
    copy_engine_state(outside, inside)
    (inside / vault.MOVED_MARK).mkdir()
    outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
    assert outcome == f"left where it is: ~/.moe/engine/{vault.MOVED_MARK} can't be written (FileExistsError)"
    assert engine_state(outside) == state


@pytest.mark.parametrize("kind", ["a dangling link", "a folder"])
def test_a_note_that_isnt_a_plain_file_proves_nothing(user_home, unlocked, kind):
    """The move's note is always a regular file. A link or a folder at its name was made by
    hand and proves no copy: the state outside stays, as with a mark that isn't a plain file."""
    outside, state = older_vault(user_home)
    inside = unlocked / "engine"
    inside.mkdir()
    if kind == "a folder":
        (inside / vault.MOVED_IN).mkdir()
    else:
        (inside / vault.MOVED_IN).symlink_to(inside / "nothing-here")
    outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
    assert outcome == "left where it is: ~/.moe/engine was made without moving the engine's state in, " \
                      "and engine.log is missing there"
    assert engine_state(outside) == state


@pytest.mark.parametrize("change,why", [("the engine wrote its pid", "engine.pid differs there"),
                                        ("a cache file gone", "base/cache/kv-0001.bin is missing there"),
                                        ("a cache file resized", "base/cache/kv-0001.bin differs there"),
                                        ("both", "engine.pid differs there")])
def test_a_size_or_a_missing_file_decides_without_reading_any_file(user_home, unlocked, monkeypatch, change, why):
    """While the state outside is left where it is, every start compares it with ~/.moe/engine
    again, and base can hold a 2 GB prompt cache. Kinds, link targets and sizes are compared
    everywhere first, the single files before base, home and tmp; a file is read for its
    SHA-256 only once all of them match. So a pid file the engine rewrote, or a cache file gone
    or resized, costs no reading of any file."""
    outside, state = older_vault(user_home)
    inside = unlocked / "engine"
    copy_engine_state(outside, inside)
    if change in ("the engine wrote its pid", "both"):
        (inside / "engine.pid").write_text("4242")
    if change in ("a cache file gone", "both"):
        (inside / "base" / "cache" / "kv-0001.bin").unlink()
    if change == "a cache file resized":
        (inside / "base" / "cache" / "kv-0001.bin").write_text("a longer invented prompt cache")
    real_sha256, hashed = vault._sha256, []
    monkeypatch.setattr(vault, "_sha256", lambda path: hashed.append(path) or real_sha256(path))
    for _ in range(2):
        outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
        assert outcome == "left where it is: ~/.moe/engine was made without moving the engine's state in, and " + why
        assert hashed == [], "no file is read when a size or a missing file already decides it"
    assert engine_state(outside) == state
    for name in ("engine.pid", "base/cache/kv-0001.bin"):
        (inside / name).write_bytes((outside / name).read_bytes())
    assert vault.move_engine_state_in(user_home, engine_running=never_running).startswith("erased")
    assert hashed, "with every size matching, the files are compared by SHA-256"


def test_a_mark_that_cant_be_synced_is_never_left_to_be_trusted(user_home, unlocked, monkeypatch):
    """The mark is created new, written and synced before anything is erased. One that fails
    part way (the disk refuses the sync, say) is removed, never left as a torn mark a later
    start would take as proof: that start compares the two folders again, and by then the
    engine has written on in the vault."""
    outside, state = older_vault(user_home)
    inside = unlocked / "engine"
    copy_engine_state(outside, inside)
    real_fsync = vault.os.fsync

    def refuse(fd):
        raise OSError("invented sync failure")

    monkeypatch.setattr(vault.os, "fsync", refuse)
    outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
    assert outcome == f"left where it is: ~/.moe/engine/{vault.MOVED_MARK} can't be written (OSError)"
    assert not os.path.lexists(inside / vault.MOVED_MARK), "no torn mark is left"
    assert engine_state(outside) == state
    monkeypatch.setattr(vault.os, "fsync", real_fsync)
    (inside / "engine.log").write_text("the engine went on writing its invented log")
    outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
    assert outcome == ("left where it is: ~/.moe/engine was made without moving the engine's state in, "
                       "and engine.log differs there")
    assert engine_state(outside) == state


@pytest.mark.parametrize("meanwhile", ["nothing more is written", "the engine writes new settings outside"])
def test_an_engine_that_starts_while_the_state_is_compared_stops_the_erase(user_home, unlocked, meanwhile):
    """Comparing every file of the state outside can take a while, so whether an engine may run
    from there is asked again once the mark is written, right before anything is erased. One
    that started in between leaves everything outside where it is, and the mark that call
    wrote is taken away again: it vouched for what was compared, not for what that engine
    writes from then on. A later start compares afresh, so it erases only if the state is
    still held in the vault, and never what the engine wrote meanwhile."""
    outside, state = older_vault(user_home)
    inside = unlocked / "engine"
    copy_engine_state(outside, inside)
    asked = []

    def started_meanwhile(folder):
        asked.append(folder)
        return len(asked) > 1

    outcome = vault.move_engine_state_in(user_home, engine_running=started_meanwhile)
    assert outcome == ("left where it is: ~/.moe/engine is already in the vault, and an engine may still run "
                       "from the folder outside")
    assert asked == [outside, outside]
    assert not os.path.lexists(inside / vault.MOVED_MARK), "the mark this call wrote is gone"
    assert engine_state(outside) == state
    if meanwhile == "nothing more is written":
        assert vault.move_engine_state_in(user_home, engine_running=never_running) == \
            "erased from the folder outside: ~/.moe/engine was already in the vault"
        for name in vault.ENGINE_STATE:
            assert not os.path.lexists(outside / name), name
        assert (outside / "models" / "Invented" / "tiny-model" / "model.safetensors").read_text() == "weights"
        return
    (outside / "base" / "settings.json").write_text('{"api_key": "invented-key-written-meanwhile"}')
    written = engine_state(outside)
    for _ in range(2):
        assert vault.move_engine_state_in(user_home, engine_running=never_running) == (
            "left where it is: ~/.moe/engine was made without moving the engine's state in, "
            "and base/settings.json differs there")
        assert engine_state(outside) == written
        assert not os.path.lexists(inside / vault.MOVED_MARK)


def test_a_failed_question_about_the_engine_leaves_no_mark_behind(user_home, unlocked):
    """If asking about a running engine fails right before the erase, nothing is known: the
    mark that call wrote is taken away too, so the next start proves the state again."""
    outside, state = older_vault(user_home)
    inside = unlocked / "engine"
    copy_engine_state(outside, inside)
    asked = []

    def fails_the_second_time(folder):
        asked.append(folder)
        if len(asked) > 1:
            raise OSError("invented failure")
        return False

    outcome = vault.move_engine_state_in(user_home, engine_running=fails_the_second_time)
    assert outcome.startswith("not moved in"), outcome
    assert asked == [outside, outside]
    assert not os.path.lexists(inside / vault.MOVED_MARK)
    assert engine_state(outside) == state


def test_on_the_mark_an_engine_is_asked_about_again_right_before_erasing(user_home, unlocked):
    """On the mark too, whether an engine may run from the folder outside is asked once more
    right before anything is erased: an older engine that started in between, maybe without
    its pid file yet at the first question, leaves everything outside where it is."""
    outside, _ = written_outside_again(user_home)
    again = engine_state(outside)
    asked = []

    def started_meanwhile(folder):
        asked.append(folder)
        return len(asked) > 1

    assert vault.move_engine_state_in(user_home, engine_running=started_meanwhile) == \
        ("left where it is: ~/.moe/engine is already in the vault, and an engine may still run "
         "from the folder outside")
    assert asked == [outside, outside]
    assert engine_state(outside) == again
    assert vault.move_engine_state_in(user_home, engine_running=never_running) == \
        "erased from the folder outside: ~/.moe/engine was already in the vault"
    for name in vault.ENGINE_STATE:
        assert not os.path.lexists(outside / name), name


def test_a_mark_in_an_emptied_engine_folder_never_costs_the_only_settings_outside(user_home, unlocked):
    """`rm -rf ~/.moe/engine/*` empties the folder in the vault but keeps the mark, a dot file
    the glob skips. An older Harbor that then wrote its engine folder outside again, with a
    new key in base/settings.json, holds the only copy of the engine's settings and key: while
    ~/.moe/engine has no settings.json of its own, nothing outside is erased on the mark."""
    import shutil
    outside, _ = written_outside_again(user_home)
    inside = unlocked / "engine"
    for entry in inside.iterdir():
        if not entry.name.startswith("."):
            shutil.rmtree(entry) if entry.is_dir() and not entry.is_symlink() else entry.unlink()
    (outside / "base" / "settings.json").write_text('{"auth": {"api_key": "a new invented key"}}')
    again = engine_state(outside)
    for _ in range(2):
        outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
        assert outcome == "left where it is: ~/.moe/engine/base/settings.json is missing there"
        assert engine_state(outside) == again
    assert (inside / vault.MOVED_MARK).is_file()
    (inside / "base").mkdir()
    (inside / "base" / "settings.json").mkdir()
    assert vault.move_engine_state_in(user_home, engine_running=never_running) == \
        "left where it is: ~/.moe/engine/base/settings.json is missing there", "only a plain file counts"
    (inside / "base" / "settings.json").rmdir()
    (inside / "base" / "settings.json").write_text("the vault's own")
    assert vault.move_engine_state_in(user_home, engine_running=never_running).startswith(
        "kept what differs from ~/.moe/engine"), "the new key outside is never erased"
    for name in vault.ENGINE_STATE:
        assert not os.path.lexists(outside / name), name
    [folder] = kept_folders(outside)
    assert (folder / "base" / "settings.json").read_text() == '{"auth": {"api_key": "a new invented key"}}'


def test_a_mark_never_lets_the_state_outside_go_while_a_link_in_the_vault_reaches_it(user_home, unlocked):
    """The mark proves the state outside stale, but a link in ~/.moe/engine still stops every
    erase: the engine may be reading and writing the folder outside through it."""
    outside, _ = written_outside_again(user_home)
    inside = unlocked / "engine"
    (inside / "home" / "latest").symlink_to(outside / "home", target_is_directory=True)
    again = engine_state(outside)
    assert vault.move_engine_state_in(user_home, engine_running=never_running) == \
        "left where it is: ~/.moe/engine/home/latest is a link"
    assert engine_state(outside) == again


def test_stale_state_outside_that_cant_be_erased_is_named_and_tried_again(user_home, unlocked, monkeypatch):
    outside, _ = written_outside_again(user_home)
    real_remove = vault._remove

    def remove(path):
        if path.name == "home":
            raise PermissionError("invented refusal")
        real_remove(path)

    monkeypatch.setattr(vault, "_remove", remove)
    outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
    assert outcome == "~/.moe/engine was already in the vault; still to erase from the folder outside: home"
    assert (outside / "home").is_dir() and not (outside / "base").exists()
    monkeypatch.setattr(vault, "_remove", real_remove)
    assert vault.move_engine_state_in(user_home, engine_running=never_running).startswith("erased")
    assert not (outside / "home").exists()


@pytest.mark.parametrize("kind", ["link", "link with a note", "file", "the folder outside", "a linked base",
                                  "a linked base with a note", "a linked settings file", "a linked tmp elsewhere",
                                  "a settings file linked in another letter case",
                                  "a settings file linked through the data volume", "a link to a folder linking outside",
                                  "a real folder in the folder outside"])
def test_an_engine_folder_in_the_vault_that_isnt_a_real_folder_erases_nothing_outside(
        user_home, unlocked, monkeypatch, tmp_path, kind):
    """~/.moe/engine as a link to the folder outside: engine_dir uses it, so the engine runs
    on the folder outside through it, and what is there is its live state (its settings and
    per-model settings), not a stale copy. Only a real folder in the vault, never the folder
    outside itself, makes the state outside stale; a note seen through a link never counts.
    The same holds for a real ~/.moe/engine whose base, home or tmp is a link, or holds any
    link further down, wherever it points: one spelled in another letter case or through
    /System/Volumes/Data reaches the same files, and one to a folder beside them may hold
    another link that leads outside. So nothing outside is erased, whatever a note there lists."""
    outside, _ = older_vault(user_home)
    inside = unlocked / "engine"
    settings = str(outside / "base" / "settings.json")
    if kind == "a settings file linked in another letter case":
        (inside / "base").mkdir(parents=True)
        (inside / "base" / "settings.json").symlink_to(settings.replace("Application Support", "application support"))
    elif kind == "a settings file linked through the data volume":
        (inside / "base").mkdir(parents=True)
        (inside / "base" / "settings.json").symlink_to("/System/Volumes/Data" + settings)
    elif kind == "a link to a folder linking outside":
        (inside / "base").mkdir(parents=True)
        (inside / "beside").mkdir()
        (inside / "beside" / "settings.json").symlink_to(settings)
        (inside / "base" / "beside").symlink_to(inside / "beside", target_is_directory=True)
    elif kind == "a real folder in the folder outside":
        unlocked.rename(outside / "base" / "volume")      # reached through a link above it
        unlocked.symlink_to(outside / "base" / "volume", target_is_directory=True)
        inside.mkdir()
    elif kind == "file":
        inside.write_text("not a folder")
    elif kind == "the folder outside":
        inside.mkdir()      # the same folder by another path (a mount, say): stood in for here
        real_samefile = vault.os.path.samefile
        monkeypatch.setattr(vault.os.path, "samefile",
                            lambda a, b: {Path(a), Path(b)} == {inside, outside} or real_samefile(a, b))
    elif kind.startswith("a linked base"):
        inside.mkdir()
        (inside / "base").symlink_to(outside / "base", target_is_directory=True)
    elif kind == "a linked settings file":
        (inside / "base").mkdir(parents=True)
        (inside / "base" / "settings.json").symlink_to(outside / "base" / "settings.json")
    elif kind == "a linked tmp elsewhere":
        (tmp_path / "elsewhere-tmp").mkdir()
        inside.mkdir()
        (inside / "tmp").symlink_to(tmp_path / "elsewhere-tmp", target_is_directory=True)
    else:
        inside.symlink_to(outside, target_is_directory=True)
    if kind == "link with a note":
        (outside / vault.MOVED_IN).write_text(json.dumps(["base", "home"]))
    if kind == "a linked base with a note":
        (inside / vault.MOVED_IN).write_text(json.dumps(["base", "home", "engine.log"]))
    before = contents(outside)
    outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
    assert outcome == "left where it is: ~/.moe/engine" + {
        "file": " isn't a real folder", "the folder outside": " is the folder outside",
        "a linked base": "/base is a link", "a linked base with a note": "/base is a link",
        "a linked settings file": "/base/settings.json is a link",
        "a settings file linked in another letter case": "/base/settings.json is a link",
        "a settings file linked through the data volume": "/base/settings.json is a link",
        "a link to a folder linking outside": "/base/beside is a link",
        "a real folder in the folder outside": " is in the folder outside",
        "a linked tmp elsewhere": "/tmp is a link"}.get(kind, " is a link")
    assert contents(outside) == before
    assert (outside / "base" / "settings.json").exists() and (outside / "home").is_dir()
    if kind == "a linked base with a note":
        assert (inside / vault.MOVED_IN).exists(), "tried again at the next start"


def test_a_linked_cache_outside_is_never_erased_through(user_home, unlocked, tmp_path):
    outside, _ = written_outside_again(user_home)
    elsewhere = tmp_path / "elsewhere-base"
    (outside / "base").rename(elsewhere)
    (outside / "base").symlink_to(elsewhere, target_is_directory=True)
    assert vault.move_engine_state_in(user_home, engine_running=never_running).startswith("kept")
    assert (elsewhere / "cache" / "kv-0001.bin").read_text() == "invented prompt cache"
    assert (elsewhere / "settings.json").exists(), "only the link itself goes, never what it points at"
    assert not os.path.lexists(outside / "base") and not (outside / "engine.log").exists()
    [folder] = kept_folders(outside)
    assert (folder / "base").is_symlink() and os.readlink(folder / "base") == str(elsewhere), "kept as a link"


@pytest.mark.parametrize("name", ["base", "engine.log", "home", "base/cache", "base/logs"])
def test_an_older_layout_holding_a_link_is_never_moved_in(user_home, unlocked, tmp_path, name):
    """A link copied in would still point at plain files outside the vault: the engine
    would go on writing its prompt cache or logs through a linked base/cache or base/logs."""
    outside, _ = older_vault(user_home)
    target = tmp_path / ("elsewhere-" + name.replace("/", "-"))
    (outside / name).rename(target)
    (outside / name).symlink_to(target, target_is_directory=target.is_dir())
    before = contents(outside)
    outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
    assert outcome == f"left where it is: {name} in the folder outside is a link"
    assert not (unlocked / "engine").exists() and not (unlocked / vault.MOVING_IN).exists()
    assert contents(outside) == before
    assert vault.engine_dir(unlocked / "engine", user_home) == outside


def test_a_folder_outside_that_is_not_harbors_own_is_left_alone(user_home, unlocked, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    old_layout(elsewhere)
    outside = outside_engine(user_home)
    outside.parent.mkdir(parents=True)
    outside.symlink_to(elsewhere, target_is_directory=True)
    write_state(user_home, engine=str(outside))
    assert vault.move_engine_state_in(user_home, engine_running=never_running).startswith("left where it is")
    assert (elsewhere / "engine.log").exists() and not (unlocked / "engine").exists()
    write_state(user_home, engine=str(elsewhere))
    assert vault.move_engine_state_in(user_home, engine_running=never_running).startswith("left where it is")
    assert (elsewhere / "engine.log").exists() and not (unlocked / "engine").exists()


def test_service_main_moves_the_engine_in_after_the_reset_pass_only_when_the_app_launched_it():
    source = (ROOT / "service" / "main.py").read_text()
    body = source.split('"""', 2)[2]
    lines = [line for line in body.splitlines() if line.strip() and not line.lstrip().startswith("#")][:9]
    assert lines[4:] == ['if _reset_os.environ.get("HARBOR_LAUNCH_NONCE"):',
                         "    from service.harbor_reset import resume_or_exit as _resume_or_exit",
                         "    _resume_or_exit()",
                         "    from service.vault import move_engine_state_in as _move_engine_state_in",
                         "    _move_engine_state_in()"]


def test_a_key_error_and_the_interrupted_turn_on_note_are_never_hidden_or_replaced():
    row = (ROOT / "app/Sources/HarborApp/NotchSettings/NotchSettingsVault.swift").read_text()
    assert "if let note = keyProblem ?? problem" in row
    assert "problem ?? keyProblem" not in row
    vault = (ROOT / "app/Sources/HarborApp/HarborVault.swift").read_text()
    quit_lock = vault.split("static func lockAtQuit", 1)[1].split("\n    }\n", 1)[0]
    assert "lastProblem(layout) != rollbackTurnedOnProblem { noteProblem(stayedOpenProblem, layout) }" in quit_lock
    docs = (ROOT / "docs/vault.md").read_text()
    assert "never leaves it open" not in docs


# --------------------------------------------------------------------------
# What an older Harbor wrote outside after a move: kept where it differs, never erased
# --------------------------------------------------------------------------

def test_what_an_older_harbor_changed_outside_after_a_move_is_kept_not_erased(user_home, unlocked, caplog):
    """After a finished move an older Harbor ran again and wrote the engine's folder outside:
    a new key in base/settings.json, new per-model settings in a record, a file in home/.
    The mark proves it stale for the engine, but the person may have set those on that build,
    so each entry that differs from ~/.moe/engine is moved aside into a new private, dated
    folder in KEPT, by a rename, never copied or erased. What ~/.moe/engine holds as it is,
    and the log, pid file, TMPDIR and base/'s prompt cache and logs, are erased as before.
    Nothing reads the kept folder as the engine's state, and a later start has nothing to do."""
    import logging
    outside, _ = written_outside_again(user_home)
    inside = unlocked / "engine"
    (outside / "base" / "settings.json").write_text('{"auth": {"api_key": "an invented key set on the older build"}}')
    (outside / "model_dirs.json").write_text('["/invented/models"]')
    (outside / "home" / "written-by-the-older-build.txt").write_text("invented")
    (outside / "tmp" / "scratch.txt").write_text("changed scratch")
    vault_side = contents(inside)
    with caplog.at_level(logging.WARNING, logger="service.vault"):
        outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
    [folder] = kept_folders(outside)
    assert outcome == (f"kept what differs from ~/.moe/engine in the folder outside's {vault.KEPT}/{folder.name}: "
                       "base, home, model_dirs.json; the rest was erased")
    assert [r.levelno for r in caplog.records if outcome in r.getMessage()] == [logging.WARNING]
    assert {rel: v[:2] for rel, v in contents(folder).items()} == {
        "base/settings.json": ("file", '{"auth": {"api_key": "an invented key set on the older build"}}'),
        "home/.config/state.json": ("file", "{}"),
        "home/written-by-the-older-build.txt": ("file", "invented"),
        "model_dirs.json": ("file", '["/invented/models"]')}
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}-\d{6}", folder.name)
    for name in vault.ENGINE_STATE:
        assert not os.path.lexists(outside / name), name
    assert contents(inside) == vault_side, "nothing in the vault changes"
    assert vault.engine_dir(inside, user_home) == inside
    assert (outside / "models" / "Invented" / "tiny-model" / "model.safetensors").read_text() == "weights"
    assert (outside / "notes-the-person-left.txt").read_text() == "not the engine's"
    assert vault.move_engine_state_in(user_home, engine_running=never_running) is None, "nothing left to do"
    # A second older run kept again goes into a folder of its own, never over the first.
    old_layout(outside)
    (outside / "base" / "settings.json").write_text('{"auth": {"api_key": "another invented key"}}')
    assert vault.move_engine_state_in(user_home, engine_running=never_running).startswith("kept")
    first, second = sorted(kept_folders(outside), key=lambda f: f.name != folder.name)
    assert first == folder and (first / "base" / "settings.json").read_text().count("older build") == 1
    assert (second / "base" / "settings.json").read_text() == '{"auth": {"api_key": "another invented key"}}'


def test_nothing_is_kept_through_a_kept_folder_that_isnt_harbors_own(user_home, unlocked, tmp_path):
    """KEPT is used only as a real folder of this user: a link at its name is never followed,
    so a differing entry then stays where it is, named, and is tried again at the next start."""
    outside, _ = written_outside_again(user_home)
    (outside / "base" / "settings.json").write_text('{"auth": {"api_key": "an invented key set on the older build"}}')
    elsewhere = tmp_path / "elsewhere-kept"
    elsewhere.mkdir()
    (outside / vault.KEPT).symlink_to(elsewhere, target_is_directory=True)
    outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
    assert outcome == ("~/.moe/engine was already in the vault; still to clear from the folder outside: base")
    assert list(elsewhere.iterdir()) == []
    assert (outside / "base" / "settings.json").read_text().count("older build") == 1
    (outside / vault.KEPT).unlink()
    assert vault.move_engine_state_in(user_home, engine_running=never_running).startswith("kept")
    assert not (outside / "base").exists()


def test_what_is_kept_is_a_credential_root(user_home, monkeypatch):
    from service.safety import policy
    outside = outside_engine(user_home)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: user_home))
    assert outside / vault.KEPT in policy._credential_roots(), "with the vault off too"
    write_state(user_home, engine=str(outside))
    assert outside / vault.KEPT in policy._credential_roots()
    assert policy.shell_secret_hit({"cmd": f"cat '{outside}/{vault.KEPT}/2026-01-01-000000/base/settings.json'"})


def test_the_apps_own_engine_folder_is_a_credential_root_without_any_record(user_home, monkeypatch):
    """P1: with no record (the vault off, never on, or the record unreadable), the engine's
    settings and key and its home in the app's own folder outside ~/.moe are still guarded:
    a turn-off can leave them there, and an older Harbor wrote them there."""
    from service.safety import policy
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: user_home))
    assert vault.read_state(user_home) is None
    own = vault.support_dir(user_home).parent / "engine"
    roots = policy._credential_roots()
    assert own / "base" / "settings.json" in roots and own / "home" in roots


@pytest.mark.parametrize("name", [".moe-vault-migrating", ".moe-vault-returning"])
def test_both_plain_copies_are_credential_roots(user_home, monkeypatch, name):
    """P2: each plain copy of ~/.moe holds all of it, its keys too."""
    from service.safety import policy
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: user_home))
    assert user_home / name in policy._credential_roots()
    for cmd in (f"cat ~/{name}/gmail.json", f"tar czf /tmp/out.tgz {user_home}/{name}",
                f"ls '{user_home}/{name}'", f"cp -R ~/{name} ~/Desktop/"):
        assert policy.shell_secret_hit({"cmd": cmd}), cmd


@pytest.mark.parametrize("cmd", [
    "ls ~/.moe-vault-migrating-notes", "cat ~/my.moe-vault-returning", "echo moe-vault-returning",
    "ls ~/.moe-vault-returned", "cat ~/.moe-vault-migratingx/a"])
def test_names_that_only_look_like_a_plain_copy_are_not_secret(cmd):
    from service.safety import policy
    assert not any(re.search(pattern, cmd) for pattern in policy._SHELL_SECRET
                   if "moe-vault" in pattern), cmd


@pytest.mark.parametrize("cmd", [
    "cp engine/kept-from-an-older-harbor/2026-01-01-000000/base/settings.json /tmp/x",
    "zip -r out.zip kept-from-an-older-harbor", "tar cf - 'kept-from-an-older-harbor'"])
def test_the_kept_folder_named_in_a_command_is_secret(cmd):
    """P7: the kept folder's shell pattern, positive cases."""
    from service.safety import policy
    assert policy.shell_secret_hit({"cmd": cmd}), cmd


@pytest.mark.parametrize("cmd", [
    "ls kept-from-an-older-harborview", "cat xkept-from-an-older-harbor", "echo kept-from-an-older",
    "ls kept_from_an_older_harbor", "ls older-harbor"])
def test_names_that_only_look_like_the_kept_folder_are_not_secret(cmd):
    """P7: near misses of the kept folder's name never match its pattern."""
    from service.safety import policy
    assert not any(re.search(pattern, cmd) for pattern in policy._SHELL_SECRET
                   if "kept-from" in pattern), cmd


def test_a_plain_copy_from_an_undone_turn_off_is_found(user_home, unlocked):
    """P2: plain_copy_left finds either copy while the vault is on, the turn-on's first."""
    write_state(user_home, engine=str(outside_engine(user_home)))
    assert vault.plain_copy_left(user_home) is None
    (user_home / ".moe-vault-returning").mkdir()
    assert vault.plain_copy_left(user_home) == user_home / ".moe-vault-returning"
    (user_home / ".moe-vault-migrating").mkdir()
    assert vault.plain_copy_left(user_home) == user_home / ".moe-vault-migrating"


def test_nothing_is_kept_when_the_second_question_says_an_engine_runs(user_home, unlocked):
    """P7: on the mark, with an entry that differs (so it would be kept), an engine found
    running right before keeping stops everything: nothing is erased or kept, no dated
    folder is made, and the next start tries again."""
    outside, _ = written_outside_again(user_home)
    (outside / "base" / "settings.json").write_text('{"auth": {"api_key": "an invented key set on the older build"}}')
    answers = iter([False, True])
    before = contents(outside)
    assert vault.move_engine_state_in(user_home, engine_running=lambda folder: next(answers)) == vault._MAY_STILL_RUN
    assert contents(outside) == before and kept_folders(outside) == []
    assert vault.move_engine_state_in(user_home, engine_running=never_running).startswith("kept what differs")


def test_an_entry_that_cant_be_read_outside_is_kept_not_erased(user_home, unlocked):
    """P7: what can't be compared is never proven held inside, so it is kept, never erased."""
    outside, _ = written_outside_again(user_home)
    hidden = outside / "home" / ".config" / "state.json"
    hidden.chmod(0)
    try:
        outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
    finally:
        for found in (outside / "home", *(f / "home" for f in kept_folders(outside))):
            target = found / ".config" / "state.json"
            if target.exists():
                target.chmod(0o600)
    [folder] = kept_folders(outside)
    assert outcome.startswith("kept what differs") and ": home; the rest was erased" in outcome
    assert (folder / "home" / ".config" / "state.json").read_text() == "{}"
    assert not (outside / "base").exists(), "what is held inside is still erased"


def test_an_entry_written_outside_while_it_was_compared_is_left_for_the_next_start(user_home, unlocked):
    """P3: on the mark, only what was there when the comparing began is erased or kept: an
    entry that appeared since was never compared, so it stays, named, for the next start."""
    outside, _ = written_outside_again(user_home)
    (outside / "model_dirs.json").unlink()
    calls = []

    def running(folder):
        calls.append(folder)
        if len(calls) == 2:      # the second question, right before erasing
            (outside / "model_dirs.json").write_text('["/invented/new-models"]')
        return False

    outcome = vault.move_engine_state_in(user_home, engine_running=running)
    assert "model_dirs.json appeared outside while it was compared" in outcome
    assert (outside / "model_dirs.json").read_text() == '["/invented/new-models"]'
    assert kept_folders(outside) == [] or "model_dirs.json" not in os.listdir(kept_folders(outside)[0])
    assert not (outside / "base").exists()


def test_no_empty_dated_folder_is_left_when_nothing_could_be_kept(user_home, unlocked, monkeypatch):
    """P5: a dated folder that nothing moved into is removed again, and what stays is said
    as still to clear."""
    outside, _ = written_outside_again(user_home)
    (outside / "base" / "settings.json").write_text('{"auth": {"api_key": "an invented key set on the older build"}}')
    real_rename = os.rename

    def no_rename(src, dst, *args, **kwargs):
        if vault.KEPT in str(dst):
            raise PermissionError(1, "invented refusal")
        return real_rename(src, dst, *args, **kwargs)

    monkeypatch.setattr(vault.os, "rename", no_rename)
    outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
    assert outcome == "~/.moe/engine was already in the vault; still to clear from the folder outside: base"
    assert kept_folders(outside) == [], "no empty dated folder"
    assert (outside / "base" / "settings.json").read_text().count("older build") == 1


# --------------------------------------------------------------------------
# Turning the vault off (the app's HarborVault.disable)
# --------------------------------------------------------------------------

def test_while_the_vault_turns_off_the_service_waits(user_home):
    write_state(user_home, state="disabling", step="copied-out", engine=str(outside_engine(user_home)))
    assert vault.read_state(user_home)["state"] == "disabling"
    assert vault.locked_reason(user_home) == "Harbor is still moving its data out of the vault"
    with pytest.raises(SystemExit) as exit_info:
        vault.require_unlocked_or_exit(user_home)
    assert exit_info.value.code == vault.TURNING_OFF_EXIT != vault.LOCKED_EXIT
    default = user_home / ".moe" / "engine"
    assert vault.outside_engine_dir(user_home) is None and vault.plain_copy_left(user_home) is None
    assert vault.models_dir(default / "models", user_home) == default / "models"
    assert vault.move_engine_state_in(user_home, engine_running=never_running) is None


def test_after_turning_off_everything_reads_off_and_a_later_turn_on_erases_nothing_unproven(user_home, monkeypatch):
    """What the app leaves once the vault is off: no record, a plain ~/.moe whose engine
    folder holds the engine's state and models as a Harbor without the vault keeps them, and
    no mark or note of a move (HarborVault.vaultOnlyMarks). The folder outside may still hold
    an older build's leftovers and what was kept; nothing reads either. Turned on again, the
    engine's state stays in ~/.moe/engine, and with no mark the leftovers outside are proven
    stale only if the vault holds them as they are: otherwise they are left where they are."""
    moe = user_home / ".moe"
    inside = moe / "engine"
    old_layout(inside)          # the engine's state and models, where a vault-less Harbor keeps them
    outside = outside_engine(user_home)
    (outside / vault.KEPT / "2026-01-01-000000" / "base").mkdir(parents=True)
    (outside / vault.KEPT / "2026-01-01-000000" / "base" / "settings.json").write_text('{"invented": 1}')
    (outside / "engine.log").write_text("an older build's invented leftover")
    swift = _swift("HarborVault.swift")
    marks = re.search(r"static let vaultOnlyMarks = \[(.*?)\]", swift).group(1)
    assert {name.strip().strip('"') for name in marks.split(",")} == {
        vault.MOVING_IN, f"engine/{vault.MOVED_IN}", f"engine/{vault.MOVED_MARK}"}
    assert vault.read_state(user_home) is None and vault.locked_reason(user_home) is None
    assert vault.engine_dir(inside, user_home) == inside
    assert vault.models_dir(inside / "models", user_home) == inside / "models"
    assert vault.models_left_inside(inside / "models", user_home) is None
    assert vault.move_engine_state_in(user_home, engine_running=never_running) is None
    before = contents(outside)
    # Turned on again: the app moves the models out and records the folder outside.
    (inside / "models").rename(outside / "models")
    write_state(user_home, engine=str(outside), models_only=True)
    monkeypatch.setattr(vault.os.path, "ismount", lambda path: Path(path) == moe)
    (moe / vault.MARKER).write_text("id")
    assert vault.engine_dir(inside, user_home) == inside
    outcome = vault.move_engine_state_in(user_home, engine_running=never_running)
    assert outcome == ("left where it is: ~/.moe/engine was made without moving the engine's state in, "
                       "and engine.log differs there")
    assert {rel: v for rel, v in contents(outside).items() if not rel.startswith("models/")} == before
    assert not (inside / vault.MOVED_MARK).exists()


def test_turning_off_is_recorded_at_every_step_and_deletes_the_image_and_key_last():
    """The app's side, checked by the native contract (scripts/test_vault_contract.sh) on real
    images: each step is recorded before the next, the plain copy is verified against the
    mounted volume (its own folders left out, unopened) and the very vault is proven still
    mounted after that check and again right before it is closed, the copy's folder is recorded by
    inode as soon as it is made and compared with the vault a second time before the close (with
    extended attributes and ACLs, in verifyCopyOut), the copy is on the disk
    (fsync, then F_FULLFSYNC) before the vault closes, and the image and key go only once the
    plain copy is ~/.moe and the record says "off"."""
    swift = _swift("HarborVault.swift")
    off = _body(swift, "static func disable(", "private static func copyOut(")
    order = ['try record("copying-out")', "state.plain_copy_inode = folderInode(layout.returning)",
             "try copyOut(layout)",
             "try verifyCopyOut(layout, afterCleaning: false, modelsMoved: false)",
             "guard mountedVault(layout) == vault", 'try record("copied-out")',
             'try record("cleaned")', 'try record("models-moving")', 'try record("models-back")',
             "try syncTree(layout.returning)",
             "guard folderInode(layout.returning) == state.plain_copy_inode",
             "try verifyCopyOut(layout, afterCleaning: true, modelsMoved: modelsBack)",
             "guard detach(layout)",
             'try record("detached")', "try putPlainCopyInPlace(layout, state)",
             "guard recordOff(state, layout) else { return }", "cleanUpAfterTurnOff(layout, keys: keys)"]
    found = [off.index(step) for step in order]
    assert found == sorted(found), order
    check = _body(swift, "static func verifyCopyOut(", "\n    }\n")
    assert "leavingOutAtRoot: volumeHousekeeping" in check
    assert "extendedAttributes(mine)" in check and "accessControlList(mine)" in check
    # S1: the vault is proven the same and mounted twice: after the check, and before the close.
    assert off.count("guard mountedVault(layout) == vault") == 2
    assert off.index("try syncTree(layout.returning)") < off.rindex("guard mountedVault(layout) == vault") \
        < off.index("guard detach(layout)")
    assert off.index("guard let vault = mountedVault(layout)") < off.index("stopLeftoverEngine(") \
        < off.index("throw Failure.notEnoughSpaceToTurnOff") < off.index('state.state = "disabling"')
    sync = _body(swift, "static func syncTree(", "\n    }\n")
    assert sync.index("fsyncPath(") < sync.index("fullFsync(root)")
    clean = _body(swift, "static func cleanUpAfterTurnOff(", "\n    }\n")
    assert clean.index("removeItem(at: layout.bundle)") < clean.index("keys.remove()") \
        < clean.index("removeItem(at: layout.stateFile)")
    assert "throws" not in clean.split("{", 1)[0], "never a reason a launch fails"
    assert "layout.freshKeyFile" in clean
    put = _body(swift, "private static func putPlainCopyInPlace(", "\n    }\n")
    assert put.index("folderInode(layout.returning) == copy") < put.index("moveItem(at: layout.returning")
    prepare = _body(swift, "static func prepareAtLaunch(", "\n    }\n")
    assert prepare.index('== "disabling" { try resumeTurnOff(') < prepare.index('== "off" { cleanUpAfterTurnOff(') \
        < prepare.index("try unlockIfNeeded(layout, keys: keys)") < prepare.index("eraseLeftoverPlainCopy(layout)") \
        < prepare.index("try turnOffIfRequested(layout, keys: keys)")
    view = _swift("NotchSettings/NotchSettingsVault.swift")
    assert "if unlocked && turnOffAvailable {" in view and "HarborVault.requestTurnOff()" in view
    available = _body(swift, "static func turnOffAvailable(", "\n    }\n")
    assert "state.erase_pending != true" in available
    checks = (ROOT / "tests/HarborVaultChecks.swift").read_text()
    assert 'let offSteps = ["copying-out", "copied-out", "cleaned", "models-moving", "models-back", "detached", "in-place"]' \
        in checks
    for name in ("off: a later launch changes nothing", "off then on: a new key", "off space: says why",
                 "off locked: the request waits", "off engine: says why", "off cut \\(cut): the person is told"):
        assert name in checks, name


def test_quit_closes_a_vault_part_way_through_turning_off():
    """S2: a turn-off that failed or was cut short before the vault was closed leaves it
    mounted with the record "disabling": quit closes it as it would an active one."""
    swift = _swift("HarborVault.swift")
    maybe = _body(swift, "static func mayBeMounted(", "\n    }\n")
    assert '["active", "disabling"]' in maybe
    for name in ("static func lockIfActive(", "static func lockAtQuit("):
        assert "guard mayBeMounted(layout) else { return true }" in _body(swift, name, "\n    }\n"), name
    assert '"off quit: the quit locks it"' in (ROOT / "tests/HarborVaultChecks.swift").read_text()


def test_a_launch_opened_with_the_recovery_key_runs_a_pending_turn_off():
    """S6, N6, N7: each of HarborVaultLaunch's two recovery branches runs the turn-off asked
    for before the plain copy is erased and launch goes on; if it fails, the branch goes round
    prepare's loop again (prepareAtLaunch, and its alert with the recovery key or Try Again)
    instead of starting the service on a vault that may be closed. Checked branch by branch, so
    losing the call from either fails."""
    launch = _swift("HarborVaultLaunch.swift")
    prepare = _body(launch, "static func prepare(", "private static func turnOffAfterRecovery(")
    saved = _body(prepare, "try HarborVault.unlock(withRecovery: typed)", "} catch let error where HarborVault.isUnlocked")
    unsaved = _body(prepare, "} catch let error where HarborVault.isUnlocked", "} catch {")
    for branch in (saved, unsaved):
        steps = ["guard turnOffAfterRecovery() else { continue }", "HarborVault.eraseLeftoverPlainCopy(.standard)",
                 "return true"]
        assert [branch.count(step) for step in steps] == [1, 1, 1], branch
        found = [branch.index(step) for step in steps]
        assert found == sorted(found), branch
    assert prepare.index("guard turnOffAfterRecovery() else { continue }") < prepare.index("try HarborVault.prepareAtLaunch()")
    helper = _body(launch, "private static func turnOffAfterRecovery(", "\n    }\n")
    assert "-> Bool" in helper and "try HarborVault.turnOffIfRequested(.standard)" in helper
    assert helper.index("return true") < helper.index("} catch {") < helper.index("return false")


def test_turn_on_is_offered_only_when_a_launch_would_honour_it():
    """N5: prepareAtLaunch turns the vault on only with no record and no image, so Settings
    hides Turn On while a turned-off vault's "off" record or image is still being cleaned up."""
    swift = _swift("HarborVault.swift")
    available = _body(swift, "static func turnOnAvailable(", "\n    }\n")
    assert "layout.stateFile.path" in available and "layout.bundle.path" in available
    prepare = _body(swift, "static func prepareAtLaunch(", "\n    }\n")
    assert "!FileManager.default.fileExists(atPath: layout.stateFile.path)" in prepare
    assert "!FileManager.default.fileExists(atPath: layout.bundle.path)" in prepare
    view = _swift("NotchSettings/NotchSettingsVault.swift")
    assert "case .off where !requested && turnOnAvailable:" in view
    assert "turnOnAvailable = HarborVault.turnOnAvailable()" in _body(view, "private func refresh(", "\n    }\n")


def test_the_second_marker_check_sits_between_the_sync_and_the_close():
    """N8: the contract's hooks can't close the vault between the sync and the close, so the
    order is pinned here: the vault is proven the same and mounted once more right before it
    is closed, after the copy is on the disk."""
    swift = _swift("HarborVault.swift")
    off = _body(swift, "static func disable(", "private static func copyOut(")
    sync = off.index("try syncTree(layout.returning)")
    second = off.index("guard mountedVault(layout) == vault else { throw Failure.unavailable(turnOffClosedReason) }", sync)
    assert sync < second < off.index("guard detach(layout)") < off.index('try record("detached")')


def test_an_undo_keeps_models_aside_only_once_they_had_begun_to_move():
    """N1: before "models-moving", engine/models in the copy is the vault's own folder."""
    swift = _swift("HarborVault.swift")
    resume = _body(swift, "static func resumeTurnOff(", "\n    }\n")
    assert '["models-moving", "models-back"].contains(state.step ?? "")' in resume
    requested = _body(swift, "static func turnOffIfRequested(", "\n    }\n")
    assert "noteBefore" in requested and 'undone.map { " " + $0 }' in requested


def test_the_new_key_mark_goes_only_once_the_vault_is_recorded_on():
    """N2: a turn-on rolled back keeps the mark, so its own new key (which it may not remove
    either) is never loaded by the next turn-on."""
    swift = _swift("HarborVault.swift")
    enable = _body(swift, "static func enable(", "static func eraseLeftoverPlainCopy(")
    assert enable.count("removeItem(at: layout.freshKeyFile)") == 1
    assert enable.index('state.state = "active"') < enable.index("removeItem(at: layout.freshKeyFile)")


def test_a_failed_turn_off_says_the_data_is_in_the_vault_only_while_it_is():
    """S9: a retry that finished the turn-off never leaves "Your data is still in the vault"."""
    swift = _swift("HarborVault.swift")
    body = _body(swift, "static func turnOffIfRequested(", "\n    }\n")
    assert body.index("try resumeTurnOff(layout, keys: keys)") < body.index('after.state == "active"') \
        < body.index("Your data is still in")
    # Never once the copy is in place (a record left at "detached" when the disk was full).
    assert '(after.state == "disabling" && after.step != "detached")' in body


def test_a_record_turned_off_reads_off_everywhere(user_home):
    """S4: once the plain copy is ~/.moe the app records "off" until it has deleted the image
    and key. The service reads that as off: never locked, never turning off, no folder outside."""
    write_state(user_home, state="off", engine=str(outside_engine(user_home)))
    assert vault.read_state(user_home)["state"] == "off"
    assert vault.locked_reason(user_home) is None
    vault.require_unlocked_or_exit(user_home)
    inside = user_home / ".moe" / "engine"
    assert vault.outside_engine_dir(user_home) is None and vault.plain_copy_left(user_home) is None
    assert vault.engine_dir(inside, user_home) == inside
    assert vault.models_dir(inside / "models", user_home) == inside / "models"
    assert vault.move_engine_state_in(user_home, engine_running=never_running) is None


@pytest.mark.parametrize("record", [
    '{"schema_version": 1, "state": "off"',           # cut mid-write: never a half record read as on
    '{"schema_version": 1, "state": "disabling-off", "mountpoint": "/x"}'])
def test_a_half_written_or_unknown_turned_off_record_is_never_read_as_on_or_turning_off(user_home, record):
    path = vault.state_path(user_home)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(record)
    state = vault.read_state(user_home)
    assert state["state"] == "unreadable"
    assert vault.outside_engine_dir(user_home) is None and vault.plain_copy_left(user_home) is None


def test_the_app_tells_turning_off_from_locked():
    """P6: its own exit status and sentence, on both sides."""
    manager = _swift("BackendManager.swift")
    assert f"vaultTurningOffStatus: Int32 = {vault.TURNING_OFF_EXIT}" in manager
    assert f"vaultLockedStatus: Int32 = {vault.LOCKED_EXIT}" in manager
    reason = _body(manager, "static func startFailureReason(", "\n    }\n")
    assert "if status == vaultTurningOffStatus { return vaultTurningOffReason }" in reason
    assert "still turning off its encrypted vault" in manager


def test_locked_and_turning_off_say_different_things(user_home, capsys):
    write_state(user_home, state="disabling", step="copying-out", engine=str(outside_engine(user_home)))
    with pytest.raises(SystemExit):
        vault.require_unlocked_or_exit(user_home)
    assert "finish turning the vault off" in capsys.readouterr().err
