"""/resetharbor also deletes provider keys left under the pre-rename Keychain services,
so keychain_legacy.copy_forward cannot bring a deleted key back on the next use.
Synthetic only: a fake `security` stands in for Keychain (keychain_legacy.LAUNCH), so no
real Keychain item is read, written or deleted."""
from __future__ import annotations

import asyncio
import subprocess

import pytest
import yaml

from service import harbor_reset as R
from service.config import keychain_legacy as legacy
from service.config import provider_credentials
from service.study import connector

URL = "https://example-provider.test"
KEY = "sk-test-INVENTED-0123456789abcdef"
OLD = legacy._PRE_RENAME["inference"]
OLD_STUDY = legacy._PRE_RENAME["study"]
NEW, NEW_STUDY = "com.renamed.inference", "com.renamed.study"


class FakeKeychain:
    """`security` over a dict of (service, account) -> key."""

    def __init__(self, items=None, fail_deletes=False):
        self.items = dict(items or {})
        self.fail_deletes = fail_deletes
        self.argvs = []

    def __call__(self, argv, input=None, **kwargs):
        self.argvs.append(list(argv))
        args = argv[1:]
        assert args != ["-i"], "a reset never writes a key"
        opts = dict(zip(args[1::2], args[2::2]))
        item = (opts.get("-s"), opts.get("-a"))
        if args[0] == "delete-generic-password":
            if self.fail_deletes:
                return subprocess.CompletedProcess(argv, 1, b"", b"denied")
            if item not in self.items:
                return subprocess.CompletedProcess(argv, legacy.NOT_FOUND, b"", b"not found")
            del self.items[item]
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        assert args[0] == "find-generic-password"
        if item not in self.items:
            return subprocess.CompletedProcess(argv, legacy.NOT_FOUND, b"", b"not found")
        if "-w" not in args:
            return subprocess.CompletedProcess(argv, 0, b"attributes", b"")
        return subprocess.CompletedProcess(argv, 0, self.items[item].encode() + b"\n", b"")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(provider_credentials, "SERVICE", NEW)
    monkeypatch.setattr(connector, "SERVICE", NEW_STUDY)
    folder = tmp_path / ".moe"
    folder.mkdir()
    config = {"inference": {"endpoints": {
        "cloud": {"enabled": True, "base_url": URL + "/", "credential_ref": "keychain:cloud"},
        "local": {"base_url": "http://127.0.0.1:8000", "credential_ref": "local_omlx"}}}}
    (folder / "config.yaml").write_text(yaml.safe_dump(config))
    return folder


def _use(monkeypatch, fake):
    monkeypatch.setattr(legacy, "LAUNCH", fake)
    return fake


def test_the_accounts_are_every_study_provider_and_every_keychain_endpoint(home):
    accounts = R.legacy_key_accounts(home)
    assert accounts["inference"] == [provider_credentials.keychain_account("cloud", URL)]
    assert set(accounts["study"]) == {a for p in connector.PROVIDERS for a in (p, p + ".pending")}


def test_a_missing_or_linked_config_still_names_the_study_accounts(tmp_path):
    folder = tmp_path / ".moe"
    folder.mkdir()
    assert R.legacy_key_accounts(folder)["inference"] == []
    (tmp_path / "elsewhere.yaml").write_text(yaml.safe_dump(
        {"x": {"base_url": URL, "credential_ref": "keychain:cloud"}}))
    (folder / "config.yaml").symlink_to(tmp_path / "elsewhere.yaml")
    accounts = R.legacy_key_accounts(folder)
    assert accounts["inference"] == [] and accounts["study"]


def test_a_reset_deletes_the_old_items_and_the_next_use_finds_nothing_to_copy(home, monkeypatch):
    account = provider_credentials.keychain_account("cloud", URL)
    other = ("com.someone.else", "openrouter")
    fake = _use(monkeypatch, FakeKeychain({(OLD, account): KEY, (OLD_STUDY, "openrouter"): KEY, other: KEY}))
    problems: list[dict] = []
    asyncio.run(R._remove_legacy_keys(home, problems))
    assert problems == []
    assert fake.items == {other: KEY}, "only the pre-rename provider items go"
    assert all("-w" not in argv for argv in fake.argvs), "a reset never reads a key"
    assert {argv[3] for argv in fake.argvs} <= {OLD, OLD_STUDY}
    # What used to bring the key back after a reset.
    assert legacy.copy_forward("study", NEW_STUDY, "openrouter") is None
    assert legacy.copy_forward("inference", NEW, account) is None


def test_a_delete_that_fails_is_reported(home, monkeypatch):
    _use(monkeypatch, FakeKeychain({(OLD_STUDY, "gemini"): KEY}, fail_deletes=True))
    problems: list[dict] = []
    asyncio.run(R._remove_legacy_keys(home, problems))
    assert [p["part"] for p in problems] == ["keychain"]


def test_nothing_is_deleted_where_the_names_never_changed(home, monkeypatch):
    fake = _use(monkeypatch, FakeKeychain())
    monkeypatch.setattr(legacy, "_PRE_RENAME", {"inference": NEW, "study": NEW_STUDY})
    asyncio.run(R._remove_legacy_keys(home, []))
    assert fake.argvs == []


def test_the_route_removes_them_before_the_home_is_erased():
    import inspect
    source = inspect.getsource(R.reset_harbor)
    assert source.index("_remove_legacy_keys(") < source.index("erase_home")
