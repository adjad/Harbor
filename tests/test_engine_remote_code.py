"""Every start of Harbor's own engine turns each model's trust_remote_code back off."""
from __future__ import annotations

import json
import os
import stat

import pytest

from service.engine import manager as engine_manager
from service.engine import profiles
from service.engine.manager import EngineError, EngineLayout, EngineManager


def _write(path, doc, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2) if not isinstance(doc, str) else doc)
    os.chmod(path, mode)


def _models(path):
    return json.loads(path.read_text())["models"]


def test_on_becomes_off_and_other_settings_stay(tmp_path):
    path = tmp_path / "model_settings.json"
    kept = {"temperature": 0.31, "top_k": 17, "is_favorite": True, "max_context_window": 12345,
            "model_alias": "mine", "unknown_future_key": {"a": [1, 2.5, None]}}
    _write(path, {"version": 4, "models": {"alpha": {**kept, "trust_remote_code": True},
                                           "beta": {"temperature": 0.2}}}, mode=0o640)
    assert profiles.turn_off_remote_code(path) == ["alpha"]
    models = _models(path)
    assert models["alpha"] == {**kept, "trust_remote_code": False}
    assert models["beta"] == {"temperature": 0.2}
    assert json.loads(path.read_text())["version"] == 4
    assert stat.S_IMODE(path.stat().st_mode) == 0o640        # same permissions
    assert [p.name for p in tmp_path.iterdir()] == ["model_settings.json"]   # no temp file left


def test_already_off_leaves_the_file_untouched(tmp_path):
    path = tmp_path / "model_settings.json"
    text = '{"version":4,  "models":{"a":{"trust_remote_code":false,"temperature":0.5},"b":{}}}'
    _write(path, text)
    before = path.stat()
    assert profiles.turn_off_remote_code(path) == []
    assert path.read_text() == text
    assert path.stat().st_mtime_ns == before.st_mtime_ns and path.stat().st_ino == before.st_ino


def test_a_missing_file_is_not_created(tmp_path):
    path = tmp_path / "base" / "model_settings.json"
    assert profiles.turn_off_remote_code(path) == []
    assert not path.exists() and not path.parent.exists()


def test_a_model_harbor_never_seeded_is_covered(tmp_path):
    path = tmp_path / "model_settings.json"
    _write(path, {"version": 4, "models": {"some-model-the-owner-added": {"trust_remote_code": True}}})
    assert profiles.turn_off_remote_code(path) == ["some-model-the-owner-added"]
    assert _models(path)["some-model-the-owner-added"]["trust_remote_code"] is False


@pytest.mark.parametrize("value", ["true", "false", "yes", 1, 2, 1.0, [0], {"x": 1}])
def test_anything_the_engine_reads_as_on_is_turned_off(tmp_path, value):
    # The engine does bool(value): even the string "false" is on.
    path = tmp_path / "model_settings.json"
    _write(path, {"models": {"a": {"trust_remote_code": value}}})
    assert profiles.turn_off_remote_code(path) == ["a"]
    assert _models(path)["a"]["trust_remote_code"] is False


@pytest.mark.parametrize("value", [False, 0, 0.0, "", None, [], {}])
def test_values_the_engine_reads_as_off_are_left_as_they_are(tmp_path, value):
    path = tmp_path / "model_settings.json"
    _write(path, {"models": {"a": {"trust_remote_code": value}}})
    before = path.read_bytes()
    assert profiles.turn_off_remote_code(path) == []
    assert path.read_bytes() == before


def test_saved_profiles_cannot_switch_it_on(tmp_path):
    # model_profiles.json is not rewritten: the engine drops the key from every profile it reads
    # (model_profiles.EXCLUDED_FROM_PROFILES) and takes it only from the model's own entry.
    settings, saved = tmp_path / "model_settings.json", tmp_path / "model_profiles.json"
    _write(settings, {"models": {"a": {"trust_remote_code": True}}})
    text = json.dumps({"version": 2, "profiles": {"a": {"fast": {"settings": {"trust_remote_code": True}}}}})
    _write(saved, text)
    profiles.turn_off_remote_code(settings)
    assert saved.read_text() == text


def test_odd_entries_do_not_stop_the_others(tmp_path):
    path = tmp_path / "model_settings.json"
    _write(path, {"models": {"junk": "oops", "none": None, "list": [1], "a": {"trust_remote_code": True}}})
    assert profiles.turn_off_remote_code(path) == ["a"]
    assert _models(path)["junk"] == "oops" and _models(path)["list"] == [1]


@pytest.mark.parametrize("text", ["{not json", "", "[1, 2]", '{"models": [1]}', '"x"', '{"models": null}',
                                  "\x00\xff"])
def test_a_corrupt_or_odd_file_is_left_alone_with_one_line(tmp_path, capsys, text):
    path = tmp_path / "model_settings.json"
    path.write_bytes(text.encode("latin-1"))
    assert profiles.turn_off_remote_code(path) == []
    assert path.read_bytes() == text.encode("latin-1")
    lines = [line for line in capsys.readouterr().out.splitlines() if line]
    assert len(lines) == 1 and "[engine]" in lines[0] and "remote code" in lines[0]


def test_an_unreadable_file_is_left_alone(tmp_path, capsys):
    path = tmp_path / "model_settings.json"
    _write(path, {"models": {"a": {"trust_remote_code": True}}}, mode=0o000)
    try:
        if os.access(path, os.R_OK):
            pytest.skip("running with rights that ignore file modes")
        assert profiles.turn_off_remote_code(path) == []
    finally:
        os.chmod(path, 0o600)
    assert _models(path)["a"]["trust_remote_code"] is True
    assert "remote code" in capsys.readouterr().out


def test_the_owners_separate_omlx_is_never_written(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    theirs = tmp_path / ".omlx" / "model_settings.json"
    text = json.dumps({"models": {"a": {"trust_remote_code": True}}})
    _write(theirs, text)
    assert profiles.turn_off_remote_code(theirs) == []
    assert theirs.read_text() == text
    link = tmp_path / "elsewhere.json"                  # a path that reaches the same file
    link.symlink_to(theirs)
    assert profiles.turn_off_remote_code(link) == []
    assert theirs.read_text() == text
    assert "separate oMLX" in capsys.readouterr().out


def _manager(tmp_path):
    return EngineManager(EngineLayout(root=tmp_path / "engine", data_dir=tmp_path / "data"),
                         port=40123, api_key="k" * 64, launcher=["/bin/true"])


def test_prepare_turns_it_off_before_the_engine_reads_the_file(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    mine = _manager(tmp_path)
    theirs = tmp_path / "home" / ".omlx" / "model_settings.json"
    text = json.dumps({"models": {"a": {"trust_remote_code": True, "temperature": 0.4}}})
    _write(theirs, text)
    path = mine.layout.base_path / "model_settings.json"
    _write(path, {"version": 4, "models": {"a": {"trust_remote_code": True, "temperature": 0.4},
                                           "gemma-4-E4B-it-oQ4e-mtp": {"trust_remote_code": True}}})
    mine.prepare()
    assert all(entry["trust_remote_code"] is False for entry in _models(path).values())
    assert _models(path)["a"]["temperature"] == 0.4
    assert theirs.read_text() == text                   # the owner's own oMLX, untouched
    # An engine restarted after a crash goes through prepare() again, so the owner's re-enabling
    # in the admin page while it ran is undone at that start too.
    doc = json.loads(path.read_text())
    doc["models"]["a"]["trust_remote_code"] = True
    path.write_text(json.dumps(doc))
    mine.prepare()
    assert _models(path)["a"]["trust_remote_code"] is False


def test_prepare_still_works_with_a_corrupt_model_settings_file(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    mine = _manager(tmp_path)
    path = mine.layout.base_path / "model_settings.json"
    _write(path, "{broken")
    mine.prepare()      # the engine ignores such a file, so it can start; seeding is the one writer
    assert mine.layout.settings_path.exists()


def test_prepare_refuses_to_start_when_it_cannot_turn_it_off(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    mine = _manager(tmp_path)
    path = mine.layout.base_path / "model_settings.json"
    _write(path, {"models": {"a": {"trust_remote_code": True}}})
    real = os.replace

    def fail(src, dst):
        if os.path.basename(dst) == "model_settings.json":
            raise OSError("disk is read-only")
        real(src, dst)
    monkeypatch.setattr(profiles, "seed", lambda *args, **kwargs: [])   # seeding writes the file too
    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(EngineError, match="remote code"):
        mine.prepare()
    monkeypatch.undo()
    assert _models(path)["a"]["trust_remote_code"] is True
