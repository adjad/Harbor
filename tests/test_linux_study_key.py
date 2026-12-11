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
