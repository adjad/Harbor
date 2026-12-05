"""The places a Linux desktop keeps secrets are credential locations: a read or a
write inside one asks first in every mode, as one inside ~/.ssh does."""
from __future__ import annotations

from pathlib import Path

import pytest

from service.safety import policy

# Each store with a file inside it, and a neighbour that only shares its prefix.
STORES = [
    (".local/share/keyrings", "login.keyring", ".local/share/keyrings-old"),
    (".local/share/kwalletd", "kdewallet.kwl", ".local/share/kwalletd-notes"),
    (".password-store", "mail/example.gpg", ".password-store-notes"),
    (".mozilla", "firefox/abcd.default/logins.json", ".mozilla-notes"),
    (".thunderbird", "abcd.default/logins.json", ".thunderbird-export"),
    (".config/google-chrome", "Default/Login Data", ".config/google-chrome-backup"),
    (".config/chromium", "Default/Cookies", ".config/chromium-backup"),
    (".config/BraveSoftware", "Brave-Browser/Default/Login Data", ".config/BraveSoftware-old"),
    (".config/microsoft-edge", "Default/Login Data", ".config/microsoft-edge-old"),
    ("snap/firefox", "common/.mozilla/firefox/abcd.default/logins.json", "snap/firefox-notes"),
    ("snap/chromium", "common/chromium/Default/Cookies", "snap/chromium-notes"),
    (".var/app/org.mozilla.firefox", ".mozilla/firefox/abcd.default/logins.json", ".var/app/org.mozilla.firefox-x"),
    (".var/app/org.mozilla.Thunderbird", ".thunderbird/abcd.default/logins.json", ".var/app/org.mozilla.Thunderbird-x"),
    (".var/app/com.google.Chrome", "config/google-chrome/Default/Login Data", ".var/app/com.google.Chrome-x"),
    (".var/app/org.chromium.Chromium", "config/chromium/Default/Cookies", ".var/app/org.chromium.Chromium-x"),
    (".var/app/com.brave.Browser", "config/BraveSoftware/Default/Login Data", ".var/app/com.brave.Browser-x"),
    (".var/app/com.microsoft.Edge", "config/microsoft-edge/Default/Login Data", ".var/app/com.microsoft.Edge-x"),
]


@pytest.fixture
def invented_home(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("HOME", str(home))
    return home


def _mode(monkeypatch, *, full_access):
    monkeypatch.setattr(policy, "_FULL_ACCESS", full_access)
    monkeypatch.setattr(policy, "_READ_ONLY", False)
    monkeypatch.setattr(policy, "_KEEP_FLOOR", True)


def test_every_store_is_a_credential_root(invented_home):
    roots = set(policy._credential_roots())
    for store, _, _ in STORES:
        assert invented_home / store in roots, store


@pytest.mark.parametrize("full_access", [False, True])
@pytest.mark.parametrize("store,inside,_neighbour", STORES)
def test_a_read_inside_a_store_asks_first_like_one_inside_ssh(
        invented_home, monkeypatch, full_access, store, inside, _neighbour):
    _mode(monkeypatch, full_access=full_access)
    path = f"~/{store}/{inside}"
    reference = policy.decide("fs_read", {"path": "~/.ssh/id_ed25519"}, "read_file")
    decision = policy.decide("fs_read", {"path": path}, "read_file")
    assert policy.credential_path_hit({"path": path}, "read_file") == path
    assert decision.tier == reference.tier == policy.Tier.CONFIRM, (decision, reference)
    # The folder itself counts, and so does its absolute form.
    assert policy.credential_path_hit({"path": f"~/{store}"}, "read_file") == f"~/{store}"
    absolute = str(invented_home / store / inside)
    assert policy.credential_path_hit({"path": absolute}, "read_file") == absolute


@pytest.mark.parametrize("store,inside,_neighbour", STORES)
def test_a_write_inside_a_store_asks_first_under_full_access(
        invented_home, monkeypatch, store, inside, _neighbour):
    _mode(monkeypatch, full_access=True)
    path = f"~/{store}/{inside}"
    ordinary = policy.decide("fs_write", {"path": "~/notes/plan.txt", "content": "x"}, "write_file")
    decision = policy.decide("fs_write", {"path": path, "content": "x"}, "write_file")
    # Full access writes an ordinary file unasked; one inside a store is still confirmed.
    assert ordinary.tier == policy.Tier.ALLOW, ordinary
    assert decision.tier == policy.Tier.CONFIRM, decision


@pytest.mark.parametrize("store,_inside,neighbour", STORES)
def test_a_folder_that_only_shares_a_prefix_is_not_caught(invented_home, store, _inside, neighbour):
    for path in (f"~/{neighbour}/readme.txt", f"~/{neighbour}"):
        assert policy.credential_path_hit({"path": path}, "read_file") is None, path


def test_an_ordinary_file_is_read_without_asking_as_before(invented_home, monkeypatch):
    _mode(monkeypatch, full_access=False)
    for path in ("~/notes/plan.txt", "~/.config/app/settings.json", "~/snap/notes/readme.txt",
                 "~/.var/app/org.example.Editor/data/readme.txt"):
        assert policy.credential_path_hit({"path": path}, "read_file") is None, path
