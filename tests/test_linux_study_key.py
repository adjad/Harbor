"""Study's key on Linux: what the Study screen saves is what Study reads, and a store that
can't answer says so in its own sentence. The keyring is a stand-in and every value is invented."""
from __future__ import annotations

import asyncio
import subprocess

import pytest

from service import hostplatform
from service.linux import secrets as S
from service.study import connector as C
from tests.test_linux_secrets import PASSPHRASE, VALUE, all_bytes, crypto, ring  # noqa: F401 - fixtures

KEY = {"kind": "study", "provider": "openrouter"}


@pytest.fixture
def client(ring, monkeypatch, tmp_path):  # noqa: F811
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from service.linux.features import security

    def no_program(*_args, **_kw):
        raise AssertionError("no program runs for a key on Linux")
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(subprocess, "run", no_program)
    monkeypatch.setattr(C, "_settings_path", lambda: tmp_path / "study.json")
    monkeypatch.setattr(C, "_cloud_available", lambda: False)
    monkeypatch.setattr(C, "_cloud_target", lambda: None)
    C.forget_key()
    app = FastAPI()
    for router in security.routers():
        app.include_router(router)
    yield TestClient(app)
    C.forget_key()


def why() -> str:
    with pytest.raises(C.StudyConnectorError) as caught:
        asyncio.run(C.complete_json("system", "user"))
    assert caught.value.code == "missing" and VALUE not in str(caught.value)
    return caught.value.message


def test_a_saved_key_reads_back_and_a_removed_one_is_gone(client):
    assert C.status()["source"] == "none" and why() == C.MESSAGES["missing"]
    assert client.post("/linux/secrets/key", json={**KEY, "key": VALUE}).status_code == 200
    assert C.status()["source"] == "study" and C.status()["ready"] and VALUE not in str(C.status())
    assert C._resolve(None)[2:] == (VALUE, "openrouter")
    assert not C._key_exists("gemini")                      # one provider's key is never the other's
    assert client.post("/linux/secrets/key", json={**KEY, "key": VALUE + "2"}).status_code == 200
    assert C._resolve(None)[2] == VALUE + "2"
    assert client.request("DELETE", "/linux/secrets/key", json=KEY).status_code == 204
    assert C.status()["source"] == "none" and why() == C.MESSAGES["missing"]


def test_a_locked_keyring_says_so_and_works_once_it_is_unlocked(client, ring):  # noqa: F811
    client.post("/linux/secrets/key", json={**KEY, "key": VALUE})
    C.forget_key()
    ring.locked = True
    assert why() == S.KEYRING_LOCKED
    assert ring.prompts == 0                                # reading never brings up a dialog
    ring.locked = False
    assert C._resolve(None)[2] == VALUE                     # at once, with nothing held


def test_no_store_means_its_sentence_and_no_key_anywhere(client, ring, tmp_path):  # noqa: F811
    ring.present = False
    refused = client.post("/linux/secrets/key", json={**KEY, "key": VALUE})
    assert refused.status_code == 409 and refused.json()["detail"] == S.NO_STORE
    assert C.status()["source"] == "none" and why() == S.NO_STORE
    assert ring.items == [] and VALUE.encode() not in all_bytes(tmp_path)


def test_the_encrypted_file_holds_it_too(client, ring, crypto, tmp_path):  # noqa: F811
    ring.present = False
    client.post("/linux/secrets/file", json={"passphrase": PASSPHRASE})
    assert client.post("/linux/secrets/key", json={**KEY, "key": VALUE}).status_code == 200
    assert C._resolve(None)[2] == VALUE and VALUE.encode() not in all_bytes(tmp_path)
    S.lock()
    C.forget_key()
    assert C.status()["source"] == "none" and why() == S.FILE_LOCKED
    client.post("/linux/secrets/unlock", json={"passphrase": PASSPHRASE})
    assert C._resolve(None)[2] == VALUE


# --- Study never starts the Mac's `security` program ---------------------------------------

@pytest.fixture
def programs(ring, monkeypatch, tmp_path):  # noqa: F811
    """Every program Study tries to start on Linux; none is started. Nothing of the key's own path is
    stubbed: the cloud connection and Google sign-in look their secrets up as they would on Linux."""
    from types import SimpleNamespace

    from service.config import google_tokens, keychain_legacy, provider_credentials
    from service.inference import remote_policy
    started = []

    class Popen:
        def __init__(self, argv, *_args, **_kw):
            started.append(argv)
            raise PermissionError("a test starts no program")
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)     # first: from here nothing below may reach a Mac
    monkeypatch.setattr(subprocess, "Popen", Popen)
    monkeypatch.setattr(C, "_settings_path", lambda: tmp_path / "study.json")
    # Both refuse under pytest before they look at the platform. Popen above is the guard here.
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    for name in ("HARBOR_KEYCHAIN_LEGACY", "HARBOR_GOOGLE_KEYCHAIN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(keychain_legacy, "LAUNCH", keychain_legacy._real_launch)
    monkeypatch.setattr(google_tokens, "LAUNCH", google_tokens._real_launch)
    origin = C.PROVIDERS["openrouter"]["origin"]
    cloud = SimpleNamespace(model="a/one", endpoint=SimpleNamespace(
        base_url=origin, api_prefix="/api/v1",
        api_key=lambda: provider_credentials.resolve_keychain("study-test", origin)))
    monkeypatch.setattr(remote_policy, "remote_only_profile", lambda: SimpleNamespace(generation_roles=("general",)))
    monkeypatch.setattr(remote_policy, "remote_default_target", lambda _role="fast": cloud)
    monkeypatch.setattr(C, "_cloud_cache", None)
    C.forget_key()
    provider_credentials.forget_failure(provider_credentials.keychain_account("study-test", origin))
    yield started
    C.forget_key()


@pytest.mark.parametrize("state", ["empty", "saved", "locked", "absent"])
def test_no_path_in_study_starts_a_program_for_a_secret(programs, ring, state):  # noqa: F811
    from service.config import google_tokens
    from service.study import ask_tools
    if state in ("saved", "locked"):
        S.set(C.SERVICE, "openrouter", VALUE)
    ring.locked, ring.present = state == "locked", state != "absent"
    for provider in C.PROVIDERS:
        C.forget_key()
        assert (C._keychain_key(provider) == VALUE) == (state == "saved" and provider == "openrouter")
        C.forget_key()
        C._key_exists(provider)
        C.set_choice(provider, "")
        C.why_not_ready()
        try:
            C._resolve(None)                            # goes on to the cloud connection's key
        except C.StudyConnectorError as error:
            assert VALUE not in str(error)
    asyncio.run(C.status_async())
    assert C._cloud_target() is not None                # so the cloud path above was really taken
    try:
        google_tokens.read("sam@example.test")          # what Study's Drive files are read with
    except google_tokens.Unavailable:
        pass
    assert ask_tools._HERE and programs == []


def test_the_macs_own_read_refuses_on_linux_and_is_the_only_one_in_study(programs):
    from pathlib import Path
    with pytest.raises(PermissionError):
        C._security(["find-generic-password", "-s", C.SERVICE, "-a", "openrouter"])
    assert programs == []
    folder = Path(C.__file__).parent
    naming = {path.name: path.read_text(encoding="utf-8").count("/usr/bin/security") for path in folder.rglob("*.py")}
    assert {name: count for name, count in naming.items() if count} == {"connector.py": 1}


def test_a_test_run_never_starts_the_macs_keychain_program_for_study(monkeypatch):
    """Not during a test, and not from a thread that outlives one: pytest takes its own mark
    away then, and the switch that conftest.py sets for the whole run is what is left."""
    import threading
    from service.config import keychain_legacy
    started, said = [], []

    class Popen:
        def __init__(self, argv, *_args, **_kw):
            started.append(argv)
            raise PermissionError("a test starts no program")

    def call():
        try:
            C._security(["find-generic-password", "-s", C.SERVICE, "-a", "openrouter", "-w"])
        except PermissionError as error:
            said.append(type(error))
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(subprocess, "Popen", Popen)                 # nothing can start, whatever happens
    monkeypatch.delenv("HARBOR_KEYCHAIN_LEGACY", raising=False)
    call()                                                          # during a test
    monkeypatch.setenv("HARBOR_KEYCHAIN_LEGACY", "off")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    thread = threading.Thread(target=call)                          # after one
    thread.start()
    thread.join()
    assert said == [keychain_legacy.RealKeychainRefused] * 2 and started == []
    C.forget_key()
    assert C._keychain_key("openrouter") is None and C._key_exists("openrouter") is False
    C.forget_key()
