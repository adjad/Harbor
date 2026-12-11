"""Passwords on Linux: the keyring, the encrypted file, and never a plain file.

The keyring here is a stand-in for SecretStorage; the real one is exercised by
linux/jail/secrets_live_check.py in CI. Every value is invented.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from service import hostplatform
from service.linux import secrets as S

PASSPHRASE = "seven invented words for a test"
VALUE = "invented-value-ZZTOP-1"


class FakeRing:
    """The parts of SecretStorage the module uses, over a dictionary."""

    def __init__(self):
        self.items, self.locked, self.has_default, self.present = [], False, True, True
        self.dismiss = self.corrupt = self.stuck = False
        self.prompts = 0
        self.hang: threading.Event | None = None
        ring = self

        class StorageError(Exception):
            pass

        class NotFound(StorageError):
            pass

        class Locked(StorageError):
            pass

        class Dismissed(StorageError):
            pass

        class NotAvailable(StorageError):
            pass

        class Item:
            def __init__(self, attributes, secret, label, modified):
                self.attributes, self.secret, self.label, self.modified = attributes, secret, label, modified

            def get_secret(self):
                if ring.locked:
                    raise Locked("locked")
                return self.secret + (b"x" if ring.corrupt else b"")

            def get_modified(self):
                return self.modified

            def get_attributes(self):
                return dict(self.attributes)

            def delete(self):
                if ring.stuck:
                    return
                if ring.locked:
                    raise Locked("locked")
                ring.items.remove(self)

        class Collection:
            def __init__(self, connection):
                if ring.hang is not None:
                    ring.hang.wait(5)
                    raise ConnectionResetError
                if not ring.has_default:
                    raise NotFound("no default")

            def is_locked(self):
                return ring.locked

            def unlock(self, timeout=None):
                assert timeout
                ring.prompts += 1
                if not ring.dismiss:
                    ring.locked = False
                return ring.dismiss

            def search_items(self, attributes):
                return iter([i for i in ring.items if attributes.items() <= i.attributes.items()])

            def create_item(self, label, attributes, secret, replace=False):
                if ring.locked:
                    raise Locked("locked")
                assert replace
                for old in [i for i in ring.items if i.attributes == attributes]:
                    ring.items.remove(old)
                ring.items.append(Item(dict(attributes), secret, label, len(ring.items)))
                return ring.items[-1]

        def get_default_collection(connection):
            ring.prompts += 1
            if ring.dismiss:
                raise Dismissed("no")
            ring.has_default = True
            return Collection(connection)

        self.Item = Item
        self.module = types.ModuleType("secretstorage")
        for name, value in {
                "Collection": Collection, "get_default_collection": get_default_collection,
                "check_service_availability": lambda connection: ring.present,
                "SecretStorageException": StorageError, "ItemNotFoundException": NotFound,
                "LockedException": Locked, "PromptDismissedException": Dismissed,
                "SecretServiceNotAvailableException": NotAvailable}.items():
            setattr(self.module, name, value)


class Sock:
    def __init__(self, ring):
        self.ring = ring

    def shutdown(self, how):
        if self.ring.hang is not None:
            self.ring.hang.set()


@pytest.fixture
def ring(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    fake = FakeRing()
    monkeypatch.setitem(sys.modules, "secretstorage", fake.module)

    def connect(watch):
        watch(Sock(fake))
        return types.SimpleNamespace(close=lambda: None)
    monkeypatch.setattr(S, "CONNECT", connect)
    # The file's cost is for a person's passphrase; a test needs only the same shape.
    monkeypatch.setattr(S, "_SCRYPT", {"n": 2 ** 10, "r": 8, "p": 1})
    monkeypatch.setattr(S, "_KEYRING", S._Keyring())
    monkeypatch.setattr(S, "_FILE", S._File())
    monkeypatch.setattr(S, "_status", None)
    monkeypatch.setattr(S, "_listeners", [])
    return fake


@pytest.fixture
def no_ring(ring):
    ring.present = False
    return ring


@pytest.fixture
def crypto():
    # In the Linux lock only: the Mac's suite runs the keyring tests and skips the file's.
    pytest.importorskip("cryptography")


def all_bytes(root: Path) -> bytes:
    return b"".join(p.read_bytes() for p in root.rglob("*") if p.is_file())


# --- the keyring -------------------------------------------------------------------------

def test_round_trip_and_not_found(ring):
    assert S.get("com.harbor.mail", "imap:a") is None
    S.set("com.harbor.mail", "imap:a", VALUE)
    assert S.get("com.harbor.mail", "imap:a") == VALUE
    assert S.exists("com.harbor.mail", "imap:a") and not S.exists("com.harbor.mail", "imap:b")
    S.set("com.harbor.mail", "imap:a", VALUE + "2")
    assert S.get("com.harbor.mail", "imap:a") == VALUE + "2" and len(ring.items) == 1
    S.delete("com.harbor.mail", "imap:a")
    S.delete("com.harbor.mail", "imap:a")
    assert S.get("com.harbor.mail", "imap:a") is None
    assert S.status()["backend"] == "keyring" and S.status()["state"] == "ready"


def test_a_locked_keyring_is_not_nothing_saved_and_never_asks_by_itself(ring):
    S.set("com.harbor.mail", "imap:a", VALUE)
    ring.locked = True
    for call in (lambda: S.get("com.harbor.mail", "imap:a"), lambda: S.set("com.harbor.mail", "b", VALUE),
                 lambda: S.delete("com.harbor.mail", "imap:a")):
        with pytest.raises(S.SecretsLocked):
            call()
    assert ring.prompts == 0
    assert S.exists("com.harbor.mail", "imap:a")
    assert S.status(fresh=True)["state"] == "locked"
    assert S.get("com.harbor.mail", "imap:a", prompt=True) == VALUE and ring.prompts == 1


def test_a_dismissed_dialog_is_locked_and_saves_nothing(ring):
    ring.locked = ring.dismiss = True
    with pytest.raises(S.SecretsLocked):
        S.set("com.harbor.mail", "a", VALUE, prompt=True)
    assert ring.items == []


def test_a_keyring_with_no_default_collection_holds_nothing_and_unlock_makes_one(ring):
    ring.has_default = False
    assert S.get("s", "a") is None and not S.exists("s", "a")
    with pytest.raises(S.SecretsLocked):
        S.set("s", "a", VALUE)
    assert S.status(fresh=True)["state"] == "locked"
    assert S.unlock()["state"] == "ready"
    S.set("s", "a", VALUE)


def test_a_write_that_does_not_read_back_is_an_error(ring):
    ring.corrupt = True
    with pytest.raises(S.SecretsError):
        S.set("s", "a", VALUE)


def test_a_keyring_that_never_answers_is_cut_off(ring, monkeypatch):
    ring.hang = threading.Event()
    monkeypatch.setattr(S, "CALL_S", 0.2)
    with pytest.raises(S.SecretsUnavailable) as caught:
        S.get("s", "a")
    assert str(caught.value) == S.KEYRING_SILENT


def test_harbor_doctor_never_waits_for_the_keyring(ring, monkeypatch):
    """Foundation's rule for doctor(): answer from what is known, at once."""
    from service.linux.features import security
    monkeypatch.setattr(S, "_asking", None)
    assert security.doctor()[0][:2] == ("Passwords", "ok")
    monkeypatch.setattr(S, "_status", None)
    ring.hang = threading.Event()
    began = time.monotonic()
    assert security.doctor()[0] == security.doctor()[0] == ("Passwords", "missing", S.NO_ANSWER_YET)
    assert time.monotonic() - began < 2
    assert len([t for t in threading.enumerate() if t.name == "keyring-status"]) == 1
    ring.hang.set()
    S._asking.join(10)
    assert not S._asking.is_alive()


def test_no_keyring_is_a_refusal_and_writes_no_file(no_ring, tmp_path):
    with pytest.raises(S.SecretsUnavailable) as caught:
        S.set("com.harbor.google", "a", VALUE)
    assert str(caught.value) == S.NO_STORE
    assert S.status()["state"] == "setup" and S.status()["backend"] == "none"
    assert VALUE.encode() not in all_bytes(tmp_path)


def test_no_session_bus_is_no_keyring(ring, monkeypatch):
    def gone(watch):
        raise S.NoKeyring
    monkeypatch.setattr(S, "CONNECT", gone)
    assert S.status(fresh=True) == {"backend": "none", "state": "setup", "detail": S.NO_STORE}
    with pytest.raises(S.SecretsUnavailable):
        S.set("s", "a", VALUE)


def test_any_other_error_is_not_a_missing_keyring(ring, monkeypatch):
    def broken(watch):
        raise ZeroDivisionError
    monkeypatch.setattr(S, "CONNECT", broken)
    assert S.status(fresh=True)["state"] == "unavailable"
    with pytest.raises(S.SecretsUnavailable):
        S.get("s", "a")


# --- a keyring Harbor has used ---------------------------------------------------------------

def test_the_file_never_hides_a_used_keyring_without_a_yes(ring, crypto):
    S.set("s", "a", VALUE)
    ring.present = False
    assert S.status(fresh=True) == {"backend": "none", "state": "setup", "detail": S.LEAVES_KEYRING,
                                    "leaves": "keyring"}
    with pytest.raises(S.SecretsError) as caught:
        S.create_file(PASSPHRASE)
    assert str(caught.value) == S.LEAVES_KEYRING and not S.file_path().exists()
    assert S.create_file(PASSPHRASE, leave_keyring=True)["state"] == "ready"


def test_a_used_keyring_with_no_default_collection_answers_unknown(ring):
    S.set("s", "a", VALUE)
    ring.has_default = False
    for call in (lambda: S.get("s", "a"), lambda: S.exists("s", "a"), lambda: S.delete("s", "a"),
                 lambda: S.delete("s", "a", prompt=True), lambda: S.set("s", "b", VALUE, prompt=True)):
        with pytest.raises(S.SecretsUnavailable) as caught:
            call()
        assert str(caught.value) == S.KEYRING_GONE
    assert not ring.has_default                     # and none was made in passing
    find = ["find-generic-password", "-s", "s", "-a", "a"]
    assert S.security_command(find).returncode == 51
    assert S.security_command(["delete-generic-password", *find[1:]]).returncode == 51


def test_the_mark_comes_before_the_first_save_and_back_with_a_read(ring, monkeypatch):
    real = ring.module.Collection.create_item

    def create(self, *args, **kwargs):
        assert S._used_mark().exists()
        return real(self, *args, **kwargs)
    monkeypatch.setattr(ring.module.Collection, "create_item", create)
    S.set("s", "a", VALUE)
    S._used_mark().unlink()
    assert S.get("s", "a") == VALUE and S._used_mark().exists()
    assert S._used_mark().read_bytes() == b""


def test_a_save_that_cannot_be_marked_is_refused(ring, tmp_path):
    (tmp_path / "data").write_text("a file where the folder should be")
    with pytest.raises(S.SecretsUnavailable):
        S.set("s", "a", VALUE)
    assert ring.items == []


def test_a_locked_keyring_that_finds_nothing_has_not_said_no(ring):
    ring.locked = True
    with pytest.raises(S.SecretsLocked):
        S.exists("s", "a")


def test_a_passing_failure_never_offers_the_file(ring, monkeypatch):
    def busy(watch):
        raise OSError(24, "too many open files")
    monkeypatch.setattr(S, "CONNECT", busy)
    assert S.status(fresh=True)["state"] == "unavailable"
    with pytest.raises(S.SecretsError):
        S.create_file(PASSPHRASE)
    assert not S.file_path().exists()


def test_a_real_session_bus_is_refused_under_tests(monkeypatch):
    with pytest.raises(S.RealKeyringRefused):
        S._real_connect(lambda sock: None)


@pytest.mark.parametrize("bad", ["", "a\0b", "x" * 4097, None, 7])
def test_unsaveable_values_are_refused(ring, bad):
    with pytest.raises(S.SecretsError):
        S.set("s", "a", bad)


def test_errors_never_carry_the_value_or_account(ring, caplog):
    ring.corrupt = True
    with pytest.raises(S.SecretsError) as caught:
        S.set("com.harbor.mail", "imap:someone", VALUE)
    shown = str(caught.value) + repr(caught.value) + caplog.text
    assert VALUE not in shown and "someone" not in shown
    assert caught.value.__cause__ is None


def test_account_names_hide_the_address():
    name = S.account_for("imap", " Ann.Fixture@Example.test ")
    assert name == S.account_for("imap", "ann.fixture@example.test") and "ann" not in name


# --- the encrypted file ------------------------------------------------------------------

def test_the_file_round_trips_and_shows_nothing(no_ring, crypto, tmp_path):
    assert S.create_file(PASSPHRASE) == {"backend": "file", "state": "ready",
                                         "detail": S.status()["detail"]}
    S.set("com.harbor.mail", "imap:recognisable", "pässwörd with spaces")
    assert S.get("com.harbor.mail", "imap:recognisable") == "pässwörd with spaces"
    raw = all_bytes(tmp_path)
    assert not S._used_mark().exists()
    for hidden in ("pässwörd", "recognisable", "com.harbor.mail", PASSPHRASE):
        assert hidden.encode() not in raw
    path = S.file_path()
    assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700


def test_a_restart_locks_the_file_until_the_passphrase(no_ring, crypto, monkeypatch):
    S.create_file(PASSPHRASE)
    S.set("s", "a", VALUE)
    monkeypatch.setattr(S, "_FILE", S._File())
    assert S.status(fresh=True)["state"] == "locked"
    for call in (lambda: S.get("s", "a"), lambda: S.set("s", "a", "other"), lambda: S.exists("s", "a")):
        with pytest.raises(S.SecretsLocked):
            call()
    with pytest.raises(S.SecretsLocked) as caught:
        S.unlock("not the passphrase")
    assert str(caught.value) == S.WRONG_PASSPHRASE
    assert S.unlock(PASSPHRASE)["state"] == "ready" and S.get("s", "a") == VALUE
    S.lock()
    with pytest.raises(S.SecretsLocked):
        S.get("s", "a")


def test_the_file_stays_the_store_when_a_keyring_appears(no_ring, crypto):
    S.create_file(PASSPHRASE)
    S.set("s", "a", VALUE)
    no_ring.present = True
    assert S.get("s", "a") == VALUE and no_ring.items == []


def test_the_file_is_not_offered_beside_a_working_or_locked_keyring(ring):
    for locked in (False, True):
        ring.locked = locked
        with pytest.raises(S.SecretsError):
            S.create_file(PASSPHRASE)
    assert not S.file_path().exists()


def test_short_passphrases_and_a_second_create_are_refused(no_ring, crypto):
    with pytest.raises(S.SecretsError):
        S.create_file("short")
    S.create_file(PASSPHRASE)
    S.set("s", "a", VALUE)
    with pytest.raises(S.SecretsError):
        S.create_file(PASSPHRASE + "2")
    assert S.get("s", "a") == VALUE


@pytest.mark.parametrize("weak", [" " * 10, "a" * 20, "ab" * 10, " " * 8 + "abcde", "half \ud800 character", None])
def test_weak_or_unusable_passphrases_are_refused(no_ring, crypto, weak):
    with pytest.raises(S.SecretsError):
        S.create_file(weak)
    assert not S.file_path().exists()
    S.create_file(PASSPHRASE)
    with pytest.raises(S.SecretsError):
        S.unlock(weak)


def test_a_full_file_refuses_one_more_and_keeps_the_rest(no_ring, crypto, monkeypatch):
    S.create_file(PASSPHRASE)
    S.set("s", "kept", VALUE)
    before = S.file_path().read_bytes()
    monkeypatch.setattr(S, "_FILE_LIMIT", len(before) + 500)
    with pytest.raises(S.SecretsError) as caught:
        S.set("s", "big", "x" * 4000)
    assert str(caught.value) == S.FULL and S.file_path().read_bytes() == before
    assert S.get("s", "kept") == VALUE


def test_the_largest_file_that_is_written_can_be_read(no_ring, crypto, monkeypatch):
    monkeypatch.setattr(S, "_FILE_LIMIT", 20_000)
    S.create_file(PASSPHRASE)
    saved = 0
    with pytest.raises(S.SecretsError):
        for saved in range(1000):
            S.set("s", str(saved), "x" * 100)
    assert saved > 10 and all(S.get("s", str(n)) == "x" * 100 for n in range(saved))


def test_another_writer_is_not_waited_for_for_ever(no_ring, crypto, monkeypatch):
    import fcntl
    S.create_file(PASSPHRASE)
    monkeypatch.setattr(S, "CALL_S", 0.1)
    monkeypatch.setattr(S, "LOOP_S", 0.1)
    with open(S.data_dir() / ".secrets.lock") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        for call in (lambda: S.set("s", "a", VALUE), lambda: S.delete("s", "a")):
            with pytest.raises(S.SecretsUnavailable) as caught:
                call()
            assert str(caught.value) == S.BUSY

        async def on_loop():
            with pytest.raises(S.SecretsUnavailable):
                S.set("s", "a", VALUE)
        asyncio.run(asyncio.wait_for(on_loop(), 5))
    S.set("s", "a", VALUE)


def test_a_thread_that_keeps_the_file_is_not_waited_for_for_ever(no_ring, crypto, monkeypatch):
    S.create_file(PASSPHRASE)
    monkeypatch.setattr(S, "CALL_S", 0.1)
    said = []

    def ask():
        for call in (lambda: S.get("s", "a"), lambda: S.exists("s", "a")):
            try:
                call()
            except S.SecretsUnavailable as error:
                said.append(str(error))
    with S._FILE._held(1):
        thread = threading.Thread(target=ask)
        thread.start()
        thread.join(5)
    assert said == [S.BUSY, S.BUSY]


def test_a_lock_file_that_cannot_be_opened_is_a_plain_refusal(no_ring, crypto):
    S.create_file(PASSPHRASE)
    lock = S.data_dir() / ".secrets.lock"
    lock.unlink()
    lock.symlink_to("elsewhere")
    with pytest.raises(S.SecretsUnavailable):
        S.set("s", "a", VALUE)


def test_a_file_that_cannot_be_seen_is_not_a_missing_one(ring, monkeypatch):
    real = os.lstat

    def lstat(path, *args, **kwargs):
        if Path(path) == S.file_path():
            raise PermissionError(13, "invented")
        return real(path, *args, **kwargs)
    monkeypatch.setattr(S.os, "lstat", lstat)
    for call in (lambda: S.set("s", "a", VALUE), lambda: S.get("s", "a"), lambda: S.create_file(PASSPHRASE)):
        with pytest.raises(S.SecretsUnavailable):
            call()
    assert ring.items == [] and S.status(fresh=True)["state"] == "unavailable"


def test_a_test_never_opens_the_persons_own_file(ring, monkeypatch):
    monkeypatch.setattr(S, "_REAL_DATA_DIRS", (S.data_dir(),))
    for call in (lambda: S.get("s", "a"), lambda: S.set("s", "a", VALUE), lambda: S.create_file(PASSPHRASE)):
        with pytest.raises(S.RealKeyringRefused):
            call()
    monkeypatch.delenv("PYTEST_CURRENT_TEST")
    monkeypatch.setenv("HARBOR_KEYCHAIN_LEGACY", "off")
    with pytest.raises(S.RealKeyringRefused):
        S.get("s", "a")
    assert S.security_command(["find-generic-password", "-s", "s", "-a", "a"]).returncode == 51


@pytest.mark.parametrize("field", ["salt", "wrapped", "nonce", "box", "wrap_nonce"])
def test_a_changed_file_is_refused(no_ring, crypto, monkeypatch, field):
    S.create_file(PASSPHRASE)
    S.set("s", "a", VALUE)
    data = json.loads(S.file_path().read_text())
    raw = bytearray(S._unb64(data[field]))
    raw[0] ^= 1
    data[field] = S._b64(bytes(raw))
    S.file_path().write_text(json.dumps(data))
    monkeypatch.setattr(S, "_FILE", S._File())
    with pytest.raises(S.SecretsError):
        S.unlock(PASSPHRASE)


def test_an_unsafe_file_is_refused(no_ring, crypto, tmp_path):
    S.create_file(PASSPHRASE)
    path = S.file_path()
    os.chmod(path, 0o644)
    assert S.status(fresh=True)["state"] == "unavailable"
    os.chmod(path, 0o600)
    path.rename(tmp_path / "elsewhere")
    path.symlink_to(tmp_path / "elsewhere")
    assert S.status(fresh=True)["state"] == "unavailable"
    path.unlink()
    os.mkfifo(path, 0o600)
    assert S.status(fresh=True)["state"] == "unavailable"


def test_a_file_naming_other_cost_settings_is_refused(no_ring, crypto):
    S.create_file(PASSPHRASE)
    data = json.loads(S.file_path().read_text())
    data["kdf"]["n"] = 2
    S.file_path().write_text(json.dumps(data))
    with pytest.raises(S.SecretsUnavailable):
        S.unlock(PASSPHRASE)


def test_two_writers_lose_nothing(no_ring, crypto):
    S.create_file(PASSPHRASE)
    other = S._File()
    other.unlock(PASSPHRASE)
    both = [S._FILE, other]

    def write(store, start):
        for n in range(start, start + 12):
            store.set("s", str(n), f"value-{n}".encode(), "", limit=5, prompt=False)
    threads = [threading.Thread(target=write, args=(store, 100 * i)) for i, store in enumerate(both)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert all(S.get("s", str(n)) == f"value-{n}" for n in [*range(12), *range(100, 112)])


# --- around both -------------------------------------------------------------------------

def test_listeners_hear_an_unlock_even_after_one_fails(no_ring, crypto):
    heard = []
    S.on_change(lambda: 1 / 0)
    S.on_change(lambda: heard.append(1))
    S.create_file(PASSPHRASE)
    assert heard == [1]


def test_the_event_loop_never_shows_a_dialog(ring):
    ring.locked = True

    async def on_loop():
        with pytest.raises(S.SecretsLocked):
            S.get("s", "a", prompt=True)
        with pytest.raises(S.SecretsError):
            S.unlock()
        with pytest.raises(S.SecretsLocked):
            await S.aget("s", "a")
    asyncio.run(on_loop())
    assert ring.prompts == 0


def test_security_command_answers_like_the_mac_program(ring):
    run = S.security_command
    find = ["find-generic-password", "-s", "com.harbor.google", "-a", "google:x"]
    assert run(find).returncode == run([*find, "-w"]).returncode == 44
    added = run(["-i"], f"add-generic-password -U -s com.harbor.google -a google:x -w {VALUE}\n".encode())
    assert added.returncode == 0 and VALUE.encode() not in added.stdout + added.stderr
    assert run(find).returncode == 0 and run(find).stdout == b""
    assert run([*find, "-w"]).stdout == VALUE.encode() + b"\n"
    ring.locked = True
    assert run([*find, "-w"]).returncode == 51
    ring.locked = False
    assert run(["delete-generic-password", *find[1:]]).returncode == 0
    assert run(["delete-generic-password", *find[1:]]).returncode == 44
    for odd in (["dump-keychain"], ["find-generic-password", "-s"], []):
        assert run(odd).returncode == 2


def test_google_tokens_use_the_store_on_linux(ring, monkeypatch):
    from service.config import google_tokens as T
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(T, "LAUNCH", lambda argv, **kw: S.security_command(argv[1:], kw.get("input")))
    T.forget_cache()
    try:
        token = "1//0invented-refresh-token"
        assert T.store("ann.fixture@example.test", token)
        T.forget_cache()
        assert T.read("ann.fixture@example.test", T.fingerprint(token)) == token
        assert T._other_services() == ()
        assert T.delete("ann.fixture@example.test") and ring.items == []
    finally:
        T.forget_cache()


# --- the routes --------------------------------------------------------------------------

@pytest.fixture
def client(ring, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from service.linux.features import security
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    app = FastAPI()
    for router in security.routers():
        app.include_router(router)
    return TestClient(app)


CLOUD = {"kind": "cloud", "name": "cloud", "base_url": "https://openrouter.ai"}


def test_a_saved_cloud_key_is_the_one_the_provider_reads(client, monkeypatch):
    from service.config import provider_credentials as P
    monkeypatch.setattr(P, "_RECENT_FAILURE", {P.keychain_account("cloud", CLOUD["base_url"]): 1e12})
    answer = client.post("/linux/secrets/key", json={**CLOUD, "base_url": "https://openrouter.ai/", "key": VALUE})
    assert answer.status_code == 200 and VALUE not in answer.text
    assert P.resolve_keychain("cloud", "https://openrouter.ai") == VALUE
    with pytest.raises(Exception):
        P.resolve_keychain("cloud", "https://elsewhere.example")
    assert client.request("DELETE", "/linux/secrets/key", json=CLOUD).status_code == 204
    with pytest.raises(Exception):
        P.resolve_keychain("cloud", "https://openrouter.ai")


@pytest.mark.parametrize("body", [
    {"kind": "vault", "key": "k"}, {"kind": "cloud", "name": "../x", "base_url": "https://a.example", "key": "k"},
    {"kind": "cloud", "name": "cloud", "base_url": "http://a.example", "key": "k"},
    {"kind": "cloud", "name": "cloud", "base_url": "https://u:p@a.example", "key": "k"},
    {"kind": "study", "provider": ["openrouter"], "key": "k"}, {**CLOUD, "key": "two words"},
    {**CLOUD, "base_url": "https://a\ud800.example", "key": "k"},
    {**CLOUD, "key": 7}, {**CLOUD}, [VALUE]])
def test_bad_key_requests_are_refused_without_an_echo(client, ring, body):
    answer = client.post("/linux/secrets/key", content=json.dumps(body))
    assert answer.status_code == 400 and ring.items == [] and VALUE not in answer.text


def test_the_file_route_needs_a_yes_to_hide_a_used_keyring(client, ring, crypto):
    S.set("s", "a", VALUE)
    ring.present = False
    assert client.get("/linux/secrets").json()["leaves"] == "keyring"
    for body in ({"passphrase": PASSPHRASE}, {"passphrase": PASSPHRASE, "leave_keyring": "true"}):
        refused = client.post("/linux/secrets/file", json=body)
        assert refused.status_code == 409 and refused.json()["detail"] == S.LEAVES_KEYRING
    agreed = client.post("/linux/secrets/file", json={"passphrase": PASSPHRASE, "leave_keyring": True})
    assert agreed.json()["state"] == "ready"


def test_half_a_character_in_a_passphrase_is_a_refusal_not_a_crash(client, ring, crypto):
    ring.present = False
    for place in ("file", "unlock"):
        answer = client.post(f"/linux/secrets/{place}", content=b'{"passphrase": "half \\ud800 a character"}')
        assert answer.status_code == 409


def test_google_sign_in_is_refused_on_linux(monkeypatch):
    from service import gmail_source, main
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)

    async def never(*args, **kwargs):
        raise AssertionError("a sign-in was started")
    monkeypatch.setattr(gmail_source, "begin_authorization", never)
    for body in ({}, {"client_id": "invented"}, {"reconnect": "ann.fixture@example.test"}):
        answer = asyncio.run(main.gmail_connect(body))
        assert answer["ok"] is False and "Google" in answer["error"]


def test_only_that_route_starts_a_google_sign_in():
    """Another caller would need the same refusal."""
    root = Path(S.__file__).resolve().parents[1]
    callers = {str(p.relative_to(root)) for p in root.rglob("*.py") if "begin_authorization(" in p.read_text()}
    assert callers == {"gmail_source.py", "main.py"}


def test_the_file_routes(client, ring, crypto):
    ring.present = False
    assert client.get("/linux/secrets").json()["state"] == "setup"
    refused = client.post("/linux/secrets/file", json={"passphrase": "short"})
    assert refused.status_code == 409 and "short" not in refused.text
    assert client.post("/linux/secrets/file", json={"passphrase": PASSPHRASE}).json()["state"] == "ready"
    S.lock()
    wrong = client.post("/linux/secrets/unlock", json={"passphrase": "wrong " + PASSPHRASE})
    assert wrong.status_code == 423 and PASSPHRASE not in wrong.text
    assert client.post("/linux/secrets/unlock", json={"passphrase": PASSPHRASE}).json()["state"] == "ready"
    assert client.post("/linux/secrets/unlock", content=b"{" * 9).status_code == 400
    assert client.post("/linux/secrets/unlock", content=b"x" * 20000).status_code == 413


# --- Reset Harbor -----------------------------------------------------------------------

def _save_three():
    S.set("com.harbor.assistant.mail", "a", "invented-mail", "Harbor mail password")
    S.set("com.harbor.assistant.calendar", "b", "invented-calendar", "CalDAV")
    S.set(S.VAULT_SERVICE, "vault-key-v1", "invented-vault", "Harbor vault key")


def _vault_folder(*inside: str) -> Path:
    folder = Path.home() / ".local" / "share" / "harbor" / "vault"
    folder.mkdir(parents=True)
    for name in inside or ("vault.json",):
        (folder / name).mkdir() if name.startswith("cipher") else (folder / name).write_text("{}")
    return folder


def test_reset_deletes_what_every_part_saved_and_nobody_elses(ring):
    _save_three()
    other = ring.Item({"xdg:schema": "org.example.Other", "application": "other"}, b"theirs", "Other", 9)
    ring.items.append(other)
    assert all(item.label.startswith("Harbor") for item in ring.items if item is not other)
    assert S.erase_all() == []
    assert ring.items == [other]
    assert not S._keyring_used() and ring.prompts == 0
    assert S.erase_all() == []                                  # nothing left to do


@pytest.mark.parametrize("inside", ["vault.json", "cipher", "cipher-being-deleted"])
def test_reset_keeps_the_key_of_an_encrypted_folder_that_stays(ring, inside):
    _vault_folder(inside)
    _save_three()
    assert S.erase_all() == []
    assert [item.attributes["service"] for item in ring.items] == [S.VAULT_SERVICE]
    assert S._keyring_used()
    assert S.get(S.VAULT_SERVICE, "vault-key-v1") == "invented-vault"


@pytest.mark.parametrize("state", ["locked", "stuck", "absent", "no default"])
def test_reset_says_what_it_could_not_delete(ring, state):
    _save_three()
    if state == "absent":
        ring.present = False
    elif state == "no default":
        ring.has_default = False
    else:
        setattr(ring, state, True)
    assert S.erase_all() == [S.LEFT_IN_KEYRING]
    assert len(ring.items) == 3 and S._keyring_used() and ring.prompts == 0


@pytest.mark.parametrize("left", [(), ("new-key-required",), ("new-key-required", "last-problem.txt", "lock")])
def test_reset_deletes_a_key_a_turned_off_vault_left(ring, left):
    """A turn-off keeps the folder, with a note when it couldn't delete the key: nothing uses it."""
    folder = Path.home() / ".local" / "share" / "harbor" / "vault"
    folder.mkdir(parents=True)
    for name in left:
        (folder / name).write_text("")
    _save_three()
    assert S.erase_all() == [] and ring.items == [] and not S._keyring_used()


@pytest.mark.parametrize("left", [(), ("new-key-required",)])
def test_with_the_vault_off_a_locked_file_goes_and_no_key_is_said_to_be_in_it(no_ring, crypto, left):
    folder = Path.home() / ".local" / "share" / "harbor" / "vault"
    folder.mkdir(parents=True)
    for name in left:
        (folder / name).write_text("")
    S.create_file("an invented passphrase")
    _save_three()
    S.lock()
    assert S.erase_all() == [] and not S.file_path().exists()


def test_reset_never_asks_a_keyring_harbor_did_not_use(ring):
    ring.locked = True
    assert S.erase_all() == []


@pytest.mark.parametrize("locked", [False, True])
def test_reset_removes_the_encrypted_file_even_when_it_is_locked(no_ring, crypto, locked):
    S.create_file("an invented passphrase")
    _save_three()
    if locked:
        S.lock()
    assert S.erase_all() == []
    assert not S.file_path().exists() and S.status(fresh=True)["state"] == "setup"


def test_reset_removes_a_damaged_file(no_ring, crypto):
    S.create_file("an invented passphrase")
    S.file_path().write_bytes(b"not a box")
    assert S.erase_all() == [] and not S.file_path().exists()


def test_reset_leaves_only_the_folders_key_in_the_file(no_ring, crypto):
    _vault_folder()
    S.create_file("an invented passphrase")
    _save_three()
    S.lock()
    before = S.file_path().read_bytes()
    assert S.erase_all() == [S.LEFT_FOR_VAULT]
    assert S.file_path().read_bytes() == before
    S.unlock("an invented passphrase")
    assert S.erase_all() == []
    assert S.get(S.VAULT_SERVICE, "vault-key-v1") == "invented-vault"
    assert S.get("com.harbor.assistant.mail", "a") is None
    S.delete(S.VAULT_SERVICE, "vault-key-v1")
    assert S.erase_all() == [] and not S.file_path().exists()


def test_reset_reaches_the_keyring_behind_the_file(ring, crypto):
    _save_three()
    ring.present = False
    S.create_file("an invented passphrase", leave_keyring=True)
    ring.present = True
    assert S.erase_all() == []
    assert not ring.items and not S.file_path().exists()


def test_the_feature_hands_reset_the_whole_store(ring):
    from service.linux.features import security
    _save_three()
    assert security.forget() == [] and not ring.items


def test_reset_works_before_the_service_has_started(no_ring, crypto):
    """harbor_reset calls it from service.main's first lines when a reset was cut off: the real
    function and libraries, in a process with no feature, no store of Harbor's and no event loop."""
    S._mark_used()
    S.create_file("an invented passphrase", leave_keyring=True)
    _save_three()
    kept = S.data_dir() / "somebody-elses"
    kept.write_text("stays")
    code = ("import json, sys, time\n"
            "from service import hostplatform as h\nh.IS_LINUX, h.IS_MACOS = True, False\n"
            "began = time.monotonic()\nfrom service.linux import secrets\nleft = secrets.erase_all()\n"
            "print(json.dumps([left, time.monotonic() - began, sorted(m for m in sys.modules if\n"
            "    m.startswith('service.') or m in ('sqlite3', 'fastapi', 'httpx', 'gi'))]))")
    env = {**{k: v for k, v in os.environ.items() if k != "PYTEST_CURRENT_TEST"},
           "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nonexistent/bus"}
    done = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1], env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-600:]
    left, took, loaded = json.loads(done.stdout)
    # The file went, locked as it was; the keyring that isn't there is named, and keeps its mark.
    assert left == [S.LEFT_IN_KEYRING] and took < 2 * S.ERASE_S
    assert not S.file_path().exists() and S._keyring_used() and kept.exists()
    assert loaded == ["service.hostplatform", "service.linux", "service.linux.secrets", "service.paths"]


def test_with_this_store_a_reset_no_longer_says_it_could_not_check(monkeypatch):
    """foundation-3's reset said so while no store could erase everything; this one can."""
    from service import harbor_reset, hostplatform
    from service.linux import capabilities

    async def forgotten():
        return []
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(capabilities, "forget", forgotten)
    assert harbor_reset._password_store() is S
    problems = []
    asyncio.run(harbor_reset._remove_legacy_keys(None, problems))
    assert problems == []
