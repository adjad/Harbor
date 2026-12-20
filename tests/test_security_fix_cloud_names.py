"""#18: a request to a cloud model leaves with the user's own name and their contacts'
names masked, not only emails and numbers, and the reply comes back with them restored.
Invented names only; the name sources are replaced, nothing reads the real Contacts.
"""
from __future__ import annotations

import pytest

from service.safety import cloud_mask

NAMES = ["Fixture Userperson", "Maya Inventedname", "Orrin Placeholder"]


@pytest.fixture(autouse=True)
def invented_sources(monkeypatch):
    monkeypatch.setattr(cloud_mask, "_name_sources", lambda: list(NAMES), raising=False)
    monkeypatch.setattr(cloud_mask, "_names_cache", (0.0, ()), raising=False)
    cloud_mask.forget()
    yield
    cloud_mask.forget()


def test_a_conversation_masker_masks_known_names_and_first_names():
    masker = cloud_mask.masker_for("fixture-conversation")
    text = "Maya Inventedname wrote to Fixture. Orrin said Maya will call."
    masked = masker.mask(text)
    for name in ("Maya", "Inventedname", "Fixture", "Orrin"):
        assert name not in masked, masked
    assert masker.unmask(masked) == text


def test_a_common_word_first_name_is_not_masked_on_its_own(monkeypatch):
    monkeypatch.setattr(cloud_mask, "_name_sources", lambda: ["May Fixturesurname"])
    masker = cloud_mask.masker_for("fixture-month")
    masked = masker.mask("May Fixturesurname is free in May.")
    assert "Fixturesurname" not in masked and masked.endswith("free in May.")


def test_names_learned_after_the_conversation_started_are_added(monkeypatch):
    masker = cloud_mask.masker_for("fixture-later")
    monkeypatch.setattr(cloud_mask, "_name_sources", lambda: NAMES + ["Quill Latecomer"])
    monkeypatch.setattr(cloud_mask, "_names_cache", (0.0, ()), raising=False)
    masker = cloud_mask.masker_for("fixture-later")
    assert "Quill" not in masker.mask("Quill Latecomer replied.")


def test_a_background_cloud_call_masks_names_too():
    from service.inference.omlx_client import OMLXClient

    class Remote:
        managed = False
        endpoint_name = "fixture_cloud"
        base_url = "https://cloud.example.invalid/v1"

    masker = OMLXClient._cloud_masker(Remote())
    assert masker is not None and "Orrin" not in masker.mask("Ask Orrin Placeholder about it.")


def test_a_full_name_in_any_case_is_masked_and_comes_back_exactly():
    masker = cloud_mask.masker_for("fixture-case")
    text = "maya inventedname said MAYA INVENTEDNAME would come"
    masked = masker.mask(text)
    assert "inventedname" not in masked.casefold()
    assert masker.unmask(masked) == text


def test_ordinary_lowercase_words_that_are_name_parts_are_left_alone(monkeypatch):
    monkeypatch.setattr(cloud_mask, "_name_sources", lambda: ["Jordan Long", "Pat Cook"])
    masker = cloud_mask.masker_for("fixture-words")
    text = "long story short, cook dinner with Jordan Long"
    masked = masker.mask(text)
    assert masked.startswith("long story short, cook dinner with [NAME_")
    assert masker.unmask(masked) == text


def test_a_person_with_a_surname_like_bank_keeps_part_masking(monkeypatch):
    monkeypatch.setattr(cloud_mask, "_name_sources", lambda: ["Samfix Bank"])
    masker = cloud_mask.masker_for("fixture-bank")
    assert "Samfix" not in masker.mask("Samfix called.")


def test_an_organisation_contact_masks_only_its_full_name(monkeypatch):
    monkeypatch.setattr(cloud_mask, "_name_sources", lambda: ["Fixture Bank of Examplia"])
    masker = cloud_mask.masker_for("fixture-org")
    masked = masker.mask("Fixture Bank of Examplia wrote. Examplia is a place.")
    assert "Fixture Bank of Examplia" not in masked and "Examplia is a place." in masked


def test_an_empty_name_list_is_cached_only_briefly(monkeypatch):
    calls = []
    monkeypatch.setattr(cloud_mask, "_name_sources", lambda: calls.append(1) or [])
    cloud_mask.known_names()
    cloud_mask.known_names()
    assert len(calls) == 1
    stamp, names = cloud_mask._names_cache
    monkeypatch.setattr(cloud_mask, "_names_cache", (stamp - cloud_mask._EMPTY_NAMES_TTL_S - 1, names))
    cloud_mask.known_names()
    assert len(calls) == 2


def test_each_background_cloud_call_gets_its_own_mapping():
    from service.inference.omlx_client import OMLXClient

    class Remote:
        managed = False
        endpoint_name = "fixture_cloud"
        base_url = "https://cloud.example.invalid/v1"

    client = Remote()
    first = OMLXClient._cloud_masker(client)
    masked = first.mask("write to fixture.person@example.invalid")
    second = OMLXClient._cloud_masker(client)
    assert second is not first and len(second) == 0
    # A placeholder from one call means nothing to the next: no value carried across.
    assert second.unmask(masked) == masked


def test_fresh_process_masker_masks_cached_contacts_on_turn_1_without_importing_imessage_tools(tmp_path):
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path

    moe = tmp_path / "moe"
    (moe / "cache").mkdir(parents=True)
    (moe / "cache" / "contacts.txt").write_text(json.dumps({"+15550199": "Zelda Quixote"}), encoding="utf-8")
    env = {**os.environ, "HARBOR_HOME": str(moe), "HOME": str(tmp_path / "home"), "HARBOR_KEYCHAIN_LEGACY": "off"}
    probe = (
        "import sys; from service.safety.cloud_mask import Masker; "
        "assert 'service.tools.imessage_tools' not in sys.modules; "
        "m = Masker(); out = m.mask('Call Zelda Quixote back'); "
        "assert 'Zelda' not in out and 'Quixote' not in out, out; "
        "assert m.unmask(out) == 'Call Zelda Quixote back', out; "
        "assert 'service.tools.imessage_tools' not in sys.modules; "
        "print('OK', out)"
    )
    done = subprocess.run([sys.executable, "-c", probe], cwd=Path(__file__).resolve().parent.parent,
                          env=env, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert done.stdout.startswith("OK [NAME_") or "OK Call [NAME_" in done.stdout


def test_importing_imessage_tools_invalidates_stale_names_cache(monkeypatch):
    import sys
    import types

    calls = []
    monkeypatch.setattr(cloud_mask, "_names_cache", (0.0, ()), raising=False)
    monkeypatch.setattr(cloud_mask, "_names_cache_modules", (False, False), raising=False)
    monkeypatch.delitem(sys.modules, "service.tools.imessage_tools", raising=False)
    monkeypatch.setattr(cloud_mask, "_name_sources", lambda: (calls.append(1) or ["Early Person"])
                        if "service.tools.imessage_tools" not in sys.modules
                        else (calls.append(2) or ["Early Person", "Late Contact"]))

    first = cloud_mask.known_names()
    assert "Early Person" in first and "Late Contact" not in first and calls == [1]
    # Calling again while loaded modules unchanged uses cache.
    assert cloud_mask.known_names() == first and calls == [1]
    # Importing imessage_tools immediately invalidates the TTL cache.
    monkeypatch.setitem(sys.modules, "service.tools.imessage_tools", types.ModuleType("service.tools.imessage_tools"))
    second = cloud_mask.known_names()
    assert "Late Contact" in second and calls == [1, 2]
