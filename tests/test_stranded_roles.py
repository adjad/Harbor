"""0.5.0: code-default roles name base Gemma, which is no longer offered. A built-in-engine
Mac with no roles of its own and only Harbor's tuned Gemma on disk must not be pointed at base."""
import json
import os

import pytest

from service import config
from service.engine import downloads, mode
from service.setup import catalog, hardware

REAL_CHECK_FAILED = downloads.check_failed
BASE, TUNED, PRE = catalog.GEMMA_E4B_MTP.id, catalog.GEMMA_E4B_HARBOR.id, catalog.GEMMA_E4B_HARBOR_PRERELEASE.id
ROLES = {"fast": BASE, "agent": BASE, "general": BASE, "vision": BASE, "coder": "Some-Coder"}


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setattr(mode, "is_bundled", lambda: True)
    monkeypatch.setattr(mode, "engine_data_dir", lambda: tmp_path)
    # Harbor's models folder follows engine_data_dir only while the encrypted vault doesn't
    # apply, which it never does under HARBOR_HOME: kept as the suite set it, or set here when
    # it isn't, so the models folder of a vault in the real home is never read.
    monkeypatch.setenv("HARBOR_HOME", os.environ.get("HARBOR_HOME") or str(tmp_path / "harbor-home"))
    monkeypatch.setattr(hardware, "current_hardware", lambda: hardware.Hardware("Test chip", 16))
    # The pinned-file check hashes multi-GB files; these folders are dummies, so it is stubbed
    # here and exercised for real in the tests that name it.
    monkeypatch.setattr(downloads, "check_failed", lambda model_id, *, cached_only=False: None)

    def put(model_id, owner="Neo-Arid"):
        folder = tmp_path / "models" / owner / model_id
        folder.mkdir(parents=True)
        (folder / "config.json").write_text("{}")
        (folder / "model.safetensors").write_bytes(b"x" * 16)
    return put


def _resolved(overlay=None):
    return config._stranded_roles({"roles": dict(ROLES)}, overlay or {})["roles"]


def test_only_the_tuned_gemma_on_disk_moves_the_base_roles_to_it(engine):
    engine(TUNED)
    roles = _resolved()
    assert {r: roles[r] for r in ("fast", "agent", "general", "vision")} == dict.fromkeys(
        ("fast", "agent", "general", "vision"), TUNED)
    assert roles["coder"] == "Some-Coder"            # a role that never named base is left alone


def test_the_pre_release_folder_counts_as_the_tuned_gemma(engine):
    engine(PRE, owner="local")
    assert _resolved()["fast"] == PRE


def test_legacy_v9_rescues_stranded_roles_and_wisp_wins_when_both_present(engine):
    v9 = catalog.GEMMA_E4B_HARBOR_V9.id
    engine(v9)
    assert _resolved()["agent"] == v9
    engine(TUNED)
    assert _resolved()["agent"] == TUNED


def test_an_8gb_mac_with_only_e2b_moves_the_base_roles_to_it(engine):
    engine(catalog.GEMMA_E2B_MTP.id, owner="Jundot")
    assert _resolved()["agent"] == catalog.GEMMA_E2B_MTP.id


def test_the_tuned_gemma_wins_over_e2b_when_both_are_there(engine):
    engine(catalog.GEMMA_E2B_MTP.id, owner="Jundot")
    engine(TUNED)
    assert _resolved()["agent"] == TUNED


def test_an_e2b_folder_that_fails_the_pinned_file_check_is_not_chosen(engine, monkeypatch):
    # Harbor refuses these files in setup, so the roles must not be moved onto them.
    engine(catalog.GEMMA_E2B_MTP.id, owner="Jundot")
    monkeypatch.setattr(downloads, "check_failed", REAL_CHECK_FAILED)     # the real check, on dummy files
    monkeypatch.setattr(hardware, "current_hardware", lambda: hardware.Hardware("Test chip", 8))
    assert downloads.check_failed(catalog.GEMMA_E2B_MTP.id, cached_only=True) is not None
    assert _resolved()["fast"] == BASE


def test_a_right_sized_e2b_that_fails_startups_hash_leaves_the_cached_roles(engine, tmp_path, monkeypatch):
    # The roles are first read before startup's warm check has hashed anything, so a right-sized
    # copy passes the cached-only check. Once the hash shows the copy differs, the next read of
    # the config must stop pointing the roles at it instead of reusing the earlier answer.
    import dataclasses
    import hashlib
    engine(catalog.GEMMA_E2B_MTP.id, owner="Jundot")
    monkeypatch.setattr(downloads, "check_failed", REAL_CHECK_FAILED)
    monkeypatch.setattr(hardware, "current_hardware", lambda: hardware.Hardware("Test chip", 8))
    tested = dataclasses.replace(catalog.GEMMA_E2B_MTP, pinned_files=(
        ("config.json", hashlib.sha256(b"{}").hexdigest(), 2),
        ("model.safetensors", hashlib.sha256(b"y" * 16).hexdigest(), 16)))     # same size, other bytes
    real_by_id = catalog.by_id
    monkeypatch.setattr(catalog, "by_id", lambda model_id: tested if model_id == tested.id else real_by_id(model_id))
    monkeypatch.setattr(config, "USER_CONFIG", tmp_path / "cfg" / "config.yaml")
    config.models_config.cache_clear()
    try:
        assert config.models_config()["roles"]["fast"] == tested.id       # not hashed yet: passes
        downloads.warm_checks()
        assert downloads.check_failed(tested.id, cached_only=True) == "mismatch"
        assert config.models_config()["roles"]["fast"] == BASE
    finally:
        config.models_config.cache_clear()


def test_a_pinned_folder_that_passes_the_check_is_still_chosen(engine, monkeypatch):
    engine(catalog.GEMMA_E2B_MTP.id, owner="Jundot")
    asked = []
    monkeypatch.setattr(downloads, "check_failed",
                        lambda model_id, *, cached_only=False: asked.append((model_id, cached_only)))
    assert _resolved()["fast"] == catalog.GEMMA_E2B_MTP.id
    assert asked == [(catalog.GEMMA_E2B_MTP.id, True)]      # cached_only: config never hashes a 3.7 GB file


def test_a_failing_tuned_gemma_leaves_e2b_to_be_chosen(engine, monkeypatch):
    engine(catalog.GEMMA_E2B_MTP.id, owner="Jundot")
    engine(TUNED)
    monkeypatch.setattr(downloads, "check_failed",
                        lambda model_id, *, cached_only=False: "mismatch" if model_id == TUNED else None)
    assert _resolved()["agent"] == catalog.GEMMA_E2B_MTP.id


def test_an_8gb_mac_with_both_models_prefers_e2b_which_fits(engine, monkeypatch):
    engine(catalog.GEMMA_E2B_MTP.id, owner="Jundot")
    engine(TUNED)
    monkeypatch.setattr(hardware, "current_hardware", lambda: hardware.Hardware("Test chip", 8))
    assert _resolved()["agent"] == catalog.GEMMA_E2B_MTP.id


def test_an_8gb_mac_with_only_the_tuned_gemma_still_uses_it(engine, monkeypatch):
    engine(TUNED)
    monkeypatch.setattr(hardware, "current_hardware", lambda: hardware.Hardware("Test chip", 8))
    assert _resolved()["agent"] == TUNED          # nothing else is installed


def test_unreadable_memory_keeps_the_tuned_gemma_first(engine, monkeypatch):
    engine(catalog.GEMMA_E2B_MTP.id, owner="Jundot")
    engine(TUNED)
    monkeypatch.setattr(hardware, "current_hardware", lambda: hardware.Hardware("Test chip", 0))
    assert _resolved()["agent"] == TUNED


def test_base_on_disk_keeps_base(engine):
    engine(TUNED)
    engine(BASE, owner="Jundot")
    assert _resolved()["fast"] == BASE


def test_nothing_on_disk_keeps_base(engine):
    assert _resolved()["fast"] == BASE


def test_an_8gb_mac_with_base_and_e2b_moves_to_e2b_which_fits(engine, monkeypatch):
    # Base Gemma E4B is on disk but this Mac's memory can't hold it; setup's own pick is E2B.
    engine(BASE, owner="Jundot")
    engine(catalog.GEMMA_E2B_MTP.id, owner="Jundot")
    monkeypatch.setattr(hardware, "current_hardware", lambda: hardware.Hardware("Test chip", 8))
    assert _resolved()["agent"] == catalog.GEMMA_E2B_MTP.id
    assert catalog.recommend(8, [BASE, catalog.GEMMA_E2B_MTP.id])["use"] == catalog.GEMMA_E2B_MTP.id


@pytest.mark.parametrize("ram, others", [
    (8, ()),                                  # only base: nothing else to run
    (8, (TUNED,)),                            # the tuned Gemma doesn't fit either
    (16, (catalog.GEMMA_E2B_MTP.id,)),        # base fits this Mac
    (16, (TUNED, catalog.GEMMA_E2B_MTP.id)),
    (0, (catalog.GEMMA_E2B_MTP.id,)),         # unreadable memory claims nothing
])
def test_base_on_disk_stays_unless_it_cannot_fit_and_another_can(engine, monkeypatch, ram, others):
    engine(BASE, owner="Jundot")
    for model_id in others:
        engine(model_id)
    monkeypatch.setattr(hardware, "current_hardware", lambda: hardware.Hardware("Test chip", ram))
    assert _resolved()["fast"] == BASE


def test_a_vault_in_the_home_is_never_looked_in(tmp_path, monkeypatch, request):
    """Run without the suite's HARBOR_HOME on a Mac with the encrypted vault on, the home's
    vault record names a models folder outside the vault. A test sees only its own folder."""
    user = tmp_path / "user"
    outside = user / "Library" / "Application Support" / "Harbor" / "engine"
    weights = outside / "models" / "Neo-Arid" / TUNED
    weights.mkdir(parents=True)
    (weights / "config.json").write_text("{}")
    (weights / "model.safetensors").write_bytes(b"x" * 16)
    record = outside.parent / "Vault" / "vault.json"
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"schema_version": 1, "state": "active", "mountpoint": str(user / ".moe"),
                                  "engine": str(outside), "models_only": True}))
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.delenv("HARBOR_HOME", raising=False)
    request.getfixturevalue("engine")               # after the home is set up, as a test's fixture runs
    assert mode.engine_model_dirs() == [tmp_path / "models"]
    assert _resolved()["fast"] == BASE, "the vault's models are not this test's"


def test_the_persons_own_roles_are_never_changed(engine):
    engine(TUNED)
    assert _resolved({"roles": {"fast": BASE}})["fast"] == BASE


def test_a_role_of_the_persons_own_leaves_the_other_stranded_roles_moving(engine):
    # Picking only a Coding model in Settings writes just that role; the roles it did not
    # name still come from the code defaults and must not fall back to a missing base.
    engine(TUNED)
    roles = _resolved({"roles": {"coder": "Some-Coder", "fast": BASE}})
    assert {r: roles[r] for r in ("agent", "general", "vision")} == dict.fromkeys(
        ("agent", "general", "vision"), TUNED)
    assert roles["coder"] == "Some-Coder" and roles["fast"] == BASE     # their own, untouched


def test_a_role_of_the_persons_own_on_an_8gb_mac_with_only_e2b(engine, monkeypatch):
    engine(catalog.GEMMA_E2B_MTP.id, owner="Jundot")
    monkeypatch.setattr(hardware, "current_hardware", lambda: hardware.Hardware("Test chip", 8))
    roles = _resolved({"roles": {"coder": "Some-Coder"}})
    assert roles["agent"] == roles["fast"] == catalog.GEMMA_E2B_MTP.id
    assert roles["coder"] == "Some-Coder"


def test_picking_only_a_coding_model_keeps_every_other_role_on_the_installed_gemma(engine, tmp_path,
                                                                                    monkeypatch):
    monkeypatch.setattr(config, "USER_CONFIG", tmp_path / "cfg" / "config.yaml")
    engine(TUNED)
    config.models_config.cache_clear()
    try:
        assert config.models_config()["roles"]["agent"] == TUNED
        config.set_roles({"coding": "Some-Coder-Model"})
        roles = config.models_config()["roles"]
        assert roles["coding"] == "Some-Coder-Model"
        assert {r: roles[r] for r in ("fast", "router", "general", "agent", "reasoning")} == dict.fromkeys(
            ("fast", "router", "general", "agent", "reasoning"), TUNED)
        assert config.role_to_model("agent") == TUNED
        assert config.role_to_model("coding") == "Some-Coder-Model"
    finally:
        config.models_config.cache_clear()


def test_external_mode_never_looks(engine, monkeypatch):
    engine(TUNED)
    monkeypatch.setattr(mode, "is_bundled", lambda: False)
    assert _resolved()["fast"] == BASE


def test_a_weightless_folder_does_not_count(engine, tmp_path):
    (tmp_path / "models" / "Neo-Arid" / TUNED).mkdir(parents=True)   # a README-only "download"
    assert _resolved()["fast"] == BASE


def test_setup_token_and_the_apply_precondition_see_the_same_roles(engine, tmp_path, monkeypatch):
    # A stranded Mac: the token (from models_config) and the automatic apply's precondition
    # (from the file under the lock) must both see the roles resolved to Gemma Harbor, or the
    # first automatic apply after a cache clear is refused.
    import yaml
    engine(TUNED)
    overlay = tmp_path / "cfg" / "config.yaml"
    monkeypatch.setattr(config, "USER_CONFIG", overlay)
    config.models_config.cache_clear()
    try:
        expected = config.setup_configuration_token()
        assert config.models_config()["roles"]["fast"] == TUNED
        config.set_roles({"fast": TUNED, "general": TUNED}, expected_configuration=expected, available_models=[])
        assert yaml.safe_load(overlay.read_text())["roles"]["fast"] == TUNED      # written, not refused
        config.models_config.cache_clear()
        with pytest.raises(config.ConfigurationPreconditionFailed):               # a stale token still is
            config.set_roles({"fast": TUNED}, expected_configuration=expected, available_models=[])
    finally:
        config.models_config.cache_clear()


def test_e2b_follows_e4b_thinking_rules():
    # Same chat template bytes as E4B, so the same two rules: thinking off is honored on
    # summaries, and the step after a tool result keeps thinking on.
    e2b, e4b = catalog.GEMMA_E2B_MTP.id, catalog.GEMMA_E4B_MTP.id
    template = lambda files: next(f for f in files if f[0] == "chat_template.jinja")   # noqa: E731
    assert template(catalog.GEMMA_E2B_FILES) == template(catalog.GEMMA_HARBOR_FILES)
    assert config.thinking_after_tool_required(e2b) and config.thinking_after_tool_required(e4b)
    assert config.no_thinking_kwargs(e2b) == config.no_thinking_kwargs(e4b) != {}
