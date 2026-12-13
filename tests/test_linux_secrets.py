"""Passwords on Linux: the keyring, the encrypted file, and never a plain file.

The keyring here is a stand-in for SecretStorage; the real one is exercised by
linux/jail/secrets_live_check.py in CI. Every value is invented.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import stat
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
    # The wait after a wrong passphrase is recorded here, not slept (see test_a_wrong_passphrase_waits_longer).
    fake.pauses = []
    monkeypatch.setattr(S, "_pause", fake.pauses.append)
    monkeypatch.setattr(S, "_wrong_count", 0)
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


# --- changing the file's passphrase -------------------------------------------------------

NEW_PASSPHRASE = "another invented passphrase, longer"


def _file_with_two(monkeypatch) -> bytes:
    S.create_file(PASSPHRASE)
    S.set("com.harbor.assistant.mail", "imap:a", VALUE)
    S.set("com.harbor.assistant.calendar", "caldav:b", "invented-calendar")
    return S.file_path().read_bytes()


def _both_there():
    assert S.get("com.harbor.assistant.mail", "imap:a") == VALUE
    assert S.get("com.harbor.assistant.calendar", "caldav:b") == "invented-calendar"


def test_a_new_passphrase_keeps_every_password(no_ring, crypto, monkeypatch):
    before = _file_with_two(monkeypatch)
    answer = S.change_passphrase(PASSPHRASE, NEW_PASSPHRASE)
    assert answer["backend"] == "file" and answer["state"] == "ready"
    _both_there()                                          # still open in this run
    after = S.file_path().read_bytes()
    assert after != before and S.file_path().stat().st_mode & 0o777 == 0o600
    monkeypatch.setattr(S, "_FILE", S._File())             # a restart
    assert S.status(fresh=True)["state"] == "locked"
    with pytest.raises(S.SecretsLocked) as caught:
        S.unlock(PASSPHRASE)
    assert str(caught.value) == S.WRONG_PASSPHRASE
    assert S.unlock(NEW_PASSPHRASE)["state"] == "ready"
    _both_there()


def test_what_opened_the_old_file_opens_nothing_after(no_ring, crypto, monkeypatch):
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    _file_with_two(monkeypatch)
    old = S._File._read()
    old_key = S._FILE._key
    S.change_passphrase(PASSPHRASE, NEW_PASSPHRASE)
    new = S._File._read()
    assert new["salt"] != old["salt"] and S._FILE._key != old_key
    with pytest.raises(S.SecretsUnavailable):              # the box key someone may have learned
        S._File()._open_box(new, old_key)
    with pytest.raises(InvalidTag):                        # the old passphrase, with the new salt
        AESGCM(S._passphrase_key(PASSPHRASE.encode(), new["salt"])).decrypt(
            new["wrap_nonce"], new["wrapped"], S._File._header(new["salt"]))


def test_another_process_with_the_file_open_must_unlock_again(no_ring, crypto, monkeypatch):
    _file_with_two(monkeypatch)
    other = S._File()                                      # the command line, say
    other.unlock(PASSPHRASE)
    S.change_passphrase(PASSPHRASE, NEW_PASSPHRASE)
    with pytest.raises(S.SecretsLocked):
        other.get("com.harbor.assistant.mail", "imap:a", limit=1.0, prompt=False)
    with pytest.raises(S.SecretsLocked):
        other.set("com.harbor.assistant.mail", "imap:a", b"x", "", limit=1.0, prompt=False)


@pytest.mark.parametrize("old, new, said", [
    ("not the passphrase at all", NEW_PASSPHRASE, S.WRONG_PASSPHRASE),
    (PASSPHRASE, "short", S.WEAK),
    (PASSPHRASE, "ab" * 10, S.WEAK),
    (PASSPHRASE, PASSPHRASE, S.SAME_PASSPHRASE),
    ("", NEW_PASSPHRASE, S.WRONG_PASSPHRASE),
    (None, NEW_PASSPHRASE, S.WRONG_PASSPHRASE),
    (PASSPHRASE, None, S.WRONG_PASSPHRASE),
    (PASSPHRASE, "x" * 1025, S.WRONG_PASSPHRASE),
])
def test_a_refused_change_changes_nothing(no_ring, crypto, monkeypatch, caplog, old, new, said):
    before = _file_with_two(monkeypatch)
    with pytest.raises(S.SecretsError) as caught:
        S.change_passphrase(old, new)
    assert str(caught.value) == said
    assert S.file_path().read_bytes() == before
    _both_there()                                          # the file stayed open
    shown = str(caught.value) + repr(caught.value) + caplog.text
    for secret in (PASSPHRASE, NEW_PASSPHRASE, VALUE):
        assert secret not in shown
    monkeypatch.setattr(S, "_FILE", S._File())
    S.unlock(PASSPHRASE)
    _both_there()


def test_the_old_passphrase_is_needed_while_the_file_is_open(no_ring, crypto, monkeypatch):
    before = _file_with_two(monkeypatch)
    assert S.status()["state"] == "ready"
    with pytest.raises(S.SecretsLocked):
        S.change_passphrase("anything but the right one", NEW_PASSPHRASE)
    assert S.file_path().read_bytes() == before


def test_a_write_that_fails_leaves_the_old_file_and_passphrase(no_ring, crypto, monkeypatch):
    from service import paths
    before = _file_with_two(monkeypatch)

    def full(path, data):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(paths, "private_write_bytes", full)
    with pytest.raises(S.SecretsUnavailable) as caught:
        S.change_passphrase(PASSPHRASE, NEW_PASSPHRASE)
    assert str(caught.value) == S.NOT_SAVED
    assert S.file_path().read_bytes() == before
    _both_there()


def test_a_change_that_cannot_be_checked_says_to_try_the_new_passphrase(no_ring, crypto, monkeypatch):
    _file_with_two(monkeypatch)
    real, reads = S._File._read, []

    def read():
        reads.append(1)
        if len(reads) == 3:                               # before the lock, under it, then the check
            raise S.SecretsUnavailable(S.DAMAGED)
        return real()
    monkeypatch.setattr(S._File, "_read", staticmethod(read))
    with pytest.raises(S.SecretsUnavailable) as caught:
        S.change_passphrase(PASSPHRASE, NEW_PASSPHRASE)
    assert str(caught.value) == S.CHANGE_UNCHECKED
    monkeypatch.setattr(S._File, "_read", staticmethod(real))
    assert S.status(fresh=True)["state"] == "locked"      # nothing half-known is kept open
    S.unlock(NEW_PASSPHRASE)
    _both_there()


def test_a_check_that_finds_other_passwords_says_to_try_the_new_passphrase(no_ring, crypto, monkeypatch):
    _file_with_two(monkeypatch)
    real, opened = S._File._open_box, []

    def open_box(self, data, key):
        opened.append(1)
        return {} if len(opened) == 2 else real(self, data, key)    # the old box, then the check
    monkeypatch.setattr(S._File, "_open_box", open_box)
    with pytest.raises(S.SecretsUnavailable) as caught:
        S.change_passphrase(PASSPHRASE, NEW_PASSPHRASE)
    assert str(caught.value) == S.CHANGE_UNCHECKED
    monkeypatch.setattr(S._File, "_open_box", real)
    assert S.status(fresh=True)["state"] == "locked"
    S.unlock(NEW_PASSPHRASE)
    _both_there()


def test_a_failure_after_the_file_is_replaced_never_says_nothing_changed(no_ring, crypto, monkeypatch):
    """The folder's fsync comes after the rename: the file is already the new one."""
    _file_with_two(monkeypatch)

    def fails():
        raise OSError(5, "Input/output error")
    monkeypatch.setattr(S._File, "_sync_folder", staticmethod(fails))
    with pytest.raises(S.SecretsUnavailable) as caught:
        S.change_passphrase(PASSPHRASE, NEW_PASSPHRASE)
    assert str(caught.value) == S.CHANGE_UNCHECKED != S.NOT_SAVED
    assert S.status(fresh=True)["state"] == "locked"
    monkeypatch.setattr(S, "_FILE", S._File())
    with pytest.raises(S.SecretsLocked):
        S.unlock(PASSPHRASE)
    S.unlock(NEW_PASSPHRASE)
    _both_there()


def test_a_wrong_passphrase_waits_longer_each_time(no_ring, crypto, monkeypatch):
    _file_with_two(monkeypatch)
    for _ in range(5):
        with pytest.raises(S.SecretsLocked):
            S.unlock("not the passphrase at all")
    assert no_ring.pauses == [0.5, 1.0, 2.0, 4.0, 4.0]
    S.unlock(PASSPHRASE)                                   # a right one starts again
    with pytest.raises(S.SecretsLocked):
        S.change_passphrase("not the passphrase at all", NEW_PASSPHRASE)
    with pytest.raises(S.SecretsLocked):
        S.unlock("still not the passphrase")
    assert no_ring.pauses[5:] == [0.5, 1.0]
    S.change_passphrase(PASSPHRASE, NEW_PASSPHRASE)
    with pytest.raises(S.SecretsLocked):
        S.unlock("not the passphrase at all")
    assert no_ring.pauses[7:] == [0.5]


def test_the_wait_holds_no_lock(no_ring, crypto, monkeypatch):
    import threading
    _file_with_two(monkeypatch)
    free = []

    def pause(wait):
        other = threading.Thread(target=lambda: free.append(S._FILE._lock.acquire(timeout=0)
                                                            and (S._FILE._lock.release() or True)))
        other.start()
        other.join()
    monkeypatch.setattr(S, "_pause", pause)
    for call in (lambda: S.unlock("not the passphrase at all"),
                 lambda: S.change_passphrase("not the passphrase at all", NEW_PASSPHRASE)):
        with pytest.raises(S.SecretsLocked):
            call()
    assert free == [True, True]


def test_the_slow_part_runs_before_the_file_is_locked(no_ring, crypto, monkeypatch):
    _file_with_two(monkeypatch)
    real, held = S._passphrase_key, []

    def derive(passphrase, salt):
        held.append(S._FILE._lock._is_owned())
        return real(passphrase, salt)
    monkeypatch.setattr(S, "_passphrase_key", derive)
    S.change_passphrase(PASSPHRASE, NEW_PASSPHRASE)
    assert held == [False, False]                          # the old one and the new one, and no third


def test_changes_at_the_same_time_derive_their_keys_one_at_a_time(no_ring, crypto, monkeypatch):
    """Each derivation holds scrypt's memory; two changes must not run theirs side by side."""
    import threading
    _file_with_two(monkeypatch)
    real, lock, now, most = S._passphrase_key, threading.Lock(), [0], [0]

    def derive(passphrase, salt):
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        time.sleep(0.02)
        try:
            return real(passphrase, salt)
        finally:
            with lock:
                now[0] -= 1
    monkeypatch.setattr(S, "_passphrase_key", derive)
    results = []

    def change(old, new):
        try:
            S.change_passphrase(old, new)
            results.append("changed")
        except S.SecretsError as e:
            results.append(type(e).__name__)
    threads = [threading.Thread(target=change, args=(PASSPHRASE, NEW_PASSPHRASE)),
               threading.Thread(target=change, args=("not the passphrase at all", NEW_PASSPHRASE + " two")),
               threading.Thread(target=change, args=(PASSPHRASE, NEW_PASSPHRASE + " three"))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert most[0] == 1
    assert results.count("changed") == 1 and results.count("SecretsLocked") == 2, results


def test_a_change_waiting_too_long_to_derive_says_busy(no_ring, crypto, monkeypatch):
    before = _file_with_two(monkeypatch)
    monkeypatch.setattr(S, "CALL_S", 0.05)
    assert S._DERIVING.acquire(timeout=1)
    try:
        with pytest.raises(S.SecretsUnavailable) as caught:
            S.change_passphrase(PASSPHRASE, NEW_PASSPHRASE)
        assert str(caught.value) == S.BUSY
        assert S.file_path().read_bytes() == before                 # not a byte written
    finally:
        S._DERIVING.release()
    _both_there()
    S.change_passphrase(PASSPHRASE, NEW_PASSPHRASE)                 # nothing was changed or held


def test_a_passphrase_changed_meanwhile_by_another_process_is_derived_again_one_at_a_time(
        no_ring, crypto, monkeypatch):
    """Between this change's first look at the file and its lock, another process changes the
    passphrase. The old one asked for is then derived again for the new salt, also one at a time."""
    _file_with_two(monkeypatch)
    real_derive, real_exclusive = S._passphrase_key, S._File._exclusive
    held, ours = [], S._FILE

    def derive(passphrase, salt):
        held.append(S._DERIVING._value == 0)                        # the semaphore is taken
        return real_derive(passphrase, salt)

    def exclusive(self, limit):
        if self is ours and not getattr(exclusive, "done", False):
            exclusive.done = True
            other = S._File()                                       # another process, its own lock and file handle
            other.change(PASSPHRASE, NEW_PASSPHRASE)
            held.append("other")
        return real_exclusive(self, limit)
    monkeypatch.setattr(S, "_passphrase_key", derive)
    monkeypatch.setattr(S._File, "_exclusive", exclusive)
    third = NEW_PASSPHRASE + " and a third"
    S.change_passphrase(NEW_PASSPHRASE, third)        # wrong for the salt it first saw, right for the new one
    mine = held[held.index("other") + 1:]
    assert held.count("other") == 1 and len(mine) == 1 and mine == [True]      # the second _deriving()
    assert all(step is True for step in held if step != "other")
    monkeypatch.setattr(S, "_FILE", S._File())
    with pytest.raises(S.SecretsLocked):
        S.unlock(NEW_PASSPHRASE)
    S.unlock(third)
    _both_there()


def test_a_keyring_has_no_passphrase_of_harbor_s_to_change(ring):
    with pytest.raises(S.SecretsError) as caught:
        S.change_passphrase(PASSPHRASE, NEW_PASSPHRASE)
    assert str(caught.value) == S.NO_PASSPHRASE and not S.file_path().exists()


def test_the_change_is_not_made_from_the_event_loop(no_ring, crypto, monkeypatch):
    before = _file_with_two(monkeypatch)
    monkeypatch.setattr(S, "_on_loop", lambda: True)
    with pytest.raises(S.SecretsError):
        S.change_passphrase(PASSPHRASE, NEW_PASSPHRASE)
    assert S.file_path().read_bytes() == before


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


# The real service.main, in its own process as Linux, with this launch's app key set.
_ASK_THE_REAL_APP = '''
import json
from service import hostplatform as h
h.IS_LINUX, h.IS_MACOS, h.IS_INTEL_MAC = True, False, False
from service import credential_pipe, gateway_link, main
from service.linux import secrets
from starlette.testclient import TestClient
reached = []
for name in ("status", "unlock", "create_file", "set", "delete", "forget_keyring", "change_passphrase"):
    setattr(secrets, name, lambda *a, _name=name, **k: reached.append(_name) or {})
credential_pipe._app_key, credential_pipe._app_launch = "k" * 64, True
phone = gateway_link.start_secret()
client = TestClient(main.app, base_url="http://127.0.0.1:8765")
key = {"x-harbor-app-key": "k" * 64}
ways = {"no key": {}, "a wrong key": {"x-harbor-app-key": "j" * 64},
        "the phone's key": {gateway_link.GATEWAY_KEY_HEADER: phone},
        "a web page": {**key, "Origin": "https://evil.example"}}
body = json.dumps({"kind": "cloud", "name": "invented", "base_url": "https://api.example.com",
                   "key": "invented", "passphrase": "an invented passphrase"})
asked = {}
for path, methods in main.app.openapi()["paths"].items():
    if path.startswith("/linux/secrets"):
        for method in methods:
            for way, headers in ways.items():
                asked[f"{method.upper()} {path}, {way}"] = client.request(
                    method, path, headers=headers, content=body).status_code
refused = list(reached)
good = client.request("DELETE", "/linux/secrets/key", headers=key, content=body).status_code
print(json.dumps({"asked": asked, "reached_when_refused": refused, "good": good, "reached": reached}))
'''


def test_only_harbor_s_own_window_reaches_these_routes(tmp_path):
    home = tmp_path / "user"
    home.mkdir()
    env = {**{k: v for k, v in os.environ.items() if not k.startswith(("HARBOR_", "XDG_"))},
           "HOME": str(home), "HARBOR_HOME": str(home / ".moe")}
    done = subprocess.run([sys.executable, "-c", _ASK_THE_REAL_APP], cwd=Path(__file__).resolve().parents[1],
                          env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-800:]
    said = json.loads(done.stdout.splitlines()[-1])
    assert {name.split(",")[0] for name in said["asked"]} == {
        "GET /linux/secrets", "POST /linux/secrets/unlock", "POST /linux/secrets/file",
        "POST /linux/secrets/key", "DELETE /linux/secrets/key", "DELETE /linux/secrets/keyring",
        "POST /linux/secrets/passphrase"}
    # A page never has the key; given it here, reading the state is all it can do.
    read = said["asked"].pop("GET /linux/secrets, a web page")
    assert read == 200 and set(said["asked"].values()) == {403}, said["asked"]
    assert said["reached_when_refused"] == ["status"]
    # The same request with the key does its work, so the refusals above are the guard's.
    assert said["good"] == 204 and said["reached"] == ["status", "delete"]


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


# --- what a store leaves behind, or loses -----------------------------------------------

def _switch_to_the_file(ring):
    """Three values saved in the keyring, which then goes; the person chooses a passphrase; it
    comes back."""
    _save_three()
    ring.present = False
    assert S.OLD_IN_KEYRING != S.LEAVES_KEYRING == S.status(fresh=True)["detail"]
    S.create_file(PASSPHRASE, leave_keyring=True)
    ring.present = True


def test_the_warning_says_the_old_values_stay_and_come_back(ring, crypto, client):
    assert "stay in that keyring" in S.LEAVES_KEYRING and "ever deleted" in S.LEAVES_KEYRING
    _switch_to_the_file(ring)
    now = client.get("/linux/secrets").json()
    assert (now["backend"], now["state"], now["old"], now["detail"]) == ("file", "ready", "keyring", S.OLD_IN_KEYRING)
    # What the warning is about: without the file the old value is back.
    S.file_path().unlink()
    assert S.get("com.harbor.assistant.mail", "a") == "invented-mail"


@pytest.fixture
def card(monkeypatch):
    """The caller is the card, as service/harbor_reset.py says. Returns a switch."""
    said = types.SimpleNamespace(answer=True)
    monkeypatch.setattr("service.harbor_reset.caller_is_shell", lambda request: said.answer, raising=False)
    return said


def test_only_the_card_may_remove_old_values(ring, crypto, client, card, monkeypatch):
    _switch_to_the_file(ring)
    S.set("com.harbor.assistant.mail", "a", "a newer one")
    page = client.request("DELETE", "/linux/secrets/keyring", json={"agreed": True},
                          headers={"Origin": "https://page.example"})
    assert page.status_code == 403
    for answer in (False, None, "yes", 1):
        card.answer = answer
        assert _forget(client).status_code == 403
    monkeypatch.setattr("service.harbor_reset.caller_is_shell", lambda request: 1 / 0)
    assert _forget(client).status_code == 403
    monkeypatch.delattr("service.harbor_reset.caller_is_shell")          # a build that can't tell
    assert _forget(client).status_code == 403 and len(ring.items) == 3


def test_only_the_card_may_change_the_passphrase(no_ring, crypto, client, card, monkeypatch):
    before = _file_with_two(monkeypatch)
    body = {"old": PASSPHRASE, "new": NEW_PASSPHRASE}
    page = client.post("/linux/secrets/passphrase", json=body, headers={"Origin": "https://page.example"})
    assert page.status_code == 403
    for answer in (False, None, "yes", 1):
        card.answer = answer
        assert client.post("/linux/secrets/passphrase", json=body).status_code == 403
    monkeypatch.delattr("service.harbor_reset.caller_is_shell")          # a build that can't tell
    assert client.post("/linux/secrets/passphrase", json=body).status_code == 403
    assert S.file_path().read_bytes() == before


def test_the_card_changes_the_passphrase(no_ring, crypto, client, card, monkeypatch):
    before = _file_with_two(monkeypatch)
    for body, code in (({"old": PASSPHRASE}, 400), ({"new": NEW_PASSPHRASE}, 400),
                       ({"old": PASSPHRASE, "new": 7}, 400),
                       ({"old": "not the passphrase at all", "new": NEW_PASSPHRASE}, 423),
                       ({"old": PASSPHRASE, "new": "short"}, 409)):
        answer = client.post("/linux/secrets/passphrase", json=body)
        assert answer.status_code == code, body
        assert PASSPHRASE not in answer.text and NEW_PASSPHRASE not in answer.text
    assert S.file_path().read_bytes() == before
    answer = client.post("/linux/secrets/passphrase", json={"old": PASSPHRASE, "new": NEW_PASSPHRASE})
    assert answer.status_code == 200 and answer.json()["state"] == "ready"
    assert PASSPHRASE not in answer.text and NEW_PASSPHRASE not in answer.text
    monkeypatch.setattr(S, "_FILE", S._File())
    S.unlock(NEW_PASSPHRASE)
    _both_there()


def _forget(client, **body):
    return client.request("DELETE", "/linux/secrets/keyring", json=body or {"agreed": True})


def _in_ring(ring):
    return sorted(item.attributes["service"] for item in ring.items)


def test_a_removal_that_stops_part_way_says_so_without_asking_to_delete_what_was_kept(
        ring, crypto, client, card, monkeypatch, caplog):
    _switch_to_the_file(ring)
    for item in list(ring.items):
        S.set(item.attributes["service"], item.attributes["account"], "invented-new")
    told = []
    monkeypatch.setattr(S, "_changed", lambda: told.append(1))
    ring.stuck = True                               # deleted items come back
    with caplog.at_level("WARNING", logger=S.__name__):
        said = _forget(client)
    assert said.status_code in (409, 423, 503) and said.json()["detail"] == S.NOT_ALL_REMOVED, said.json()
    assert "delete the entries" not in S.NOT_ALL_REMOVED and told
    assert "stopped while removing (SecretsUnavailable)" in caplog.text
    assert "invented" not in caplog.text and "com.harbor" not in caplog.text


def test_the_mark_is_updated_while_the_file_is_still_shut(ring, crypto, client, card, monkeypatch):
    _switch_to_the_file(ring)
    for item in list(ring.items):
        S.set(item.attributes["service"], item.attributes["account"], "invented-new")
    shut, seen = [False], []
    real = S._FILE._exclusive

    @contextlib.contextmanager
    def exclusive(limit):
        with real(limit):
            shut[0] = True
            try:
                yield
            finally:
                shut[0] = False
    monkeypatch.setattr(S._FILE, "_exclusive", exclusive)
    mark = S._used_mark()
    real_unlink = type(mark).unlink
    monkeypatch.setattr(type(mark), "unlink", lambda self, **k: (seen.append((self == mark, shut[0])),
                                                                 real_unlink(self, **k))[1])
    assert _forget(client).json()["kept"] == ""
    assert (True, True) in seen and (True, False) not in seen


def test_old_values_are_removed_only_where_the_file_has_its_own(ring, crypto, client, card):
    _switch_to_the_file(ring)
    every = _in_ring(ring)
    theirs = ring.Item({"xdg:schema": "org.example.Other", "application": "other", "service": "theirs"}, b"x", "Other", 9)
    unnamed = ring.Item({"xdg:schema": S.SCHEMA, "application": S.APP, "service": "unnamed"}, b"x", "Harbor", 9)
    ring.items += [theirs, unnamed]
    # The file holds nothing yet, so every one of them is the only copy.
    now = _forget(client).json()
    assert now["kept"] == S.KEPT_OLD and now["old"] == "keyring" and _in_ring(ring) == sorted([*every, "theirs", "unnamed"])
    S.set("com.harbor.assistant.mail", "a", "a newer one")
    S.set("com.harbor.assistant.mail", "another", "not the same account")
    assert _forget(client).json()["kept"] == S.KEPT_OLD
    every.remove("com.harbor.assistant.mail")
    assert _in_ring(ring) == sorted([*every, "theirs", "unnamed"])
    ring.items.remove(unnamed)
    for item in list(ring.items):
        if item is not theirs:
            S.set(item.attributes["service"], item.attributes["account"], "invented-new")
    now = _forget(client).json()
    assert now["kept"] == "" and "old" not in now and ring.items == [theirs] and not S._keyring_used()
    assert S.get("com.harbor.assistant.mail", "a") == "a newer one"


@pytest.mark.parametrize("spoil, code", [
    (lambda ring: S.lock(), 423),                                                   # no passphrase this run
    (lambda ring: S.file_path().write_bytes(b"{}"), 409),
    (lambda ring: S.file_path().write_bytes(S.file_path().read_bytes()[:-40] + b"A" * 38 + b'"}'), 409),
    (lambda ring: S.file_path().unlink(), 409),                                     # the keyring is the store
    (lambda ring: setattr(ring, "present", False), 409),
    (lambda ring: (setattr(ring, "locked", True), setattr(ring, "dismiss", True)), 423)])
def test_nothing_is_removed_when_either_store_does_not_open(ring, crypto, client, card, spoil, code):
    _switch_to_the_file(ring)
    for item in list(ring.items):
        S.set(item.attributes["service"], item.attributes["account"], "invented-new")
    spoil(ring)
    assert _forget(client).status_code == code and len(ring.items) == 3 and S._keyring_used()


def test_removal_reads_the_file_again_once_nobody_else_can_write_it(ring, crypto, client, card, monkeypatch):
    """A value that leaves the file while the person is at the keyring's dialog is not removed."""
    _switch_to_the_file(ring)
    S.set("com.harbor.assistant.mail", "a", "a newer one")
    real = S._KEYRING.open
    monkeypatch.setattr(S._KEYRING, "open", lambda **k: (real(**k), S.delete("com.harbor.assistant.mail", "a")))
    assert _forget(client).json()["kept"] == S.KEPT_OLD and len(ring.items) == 3


@pytest.mark.parametrize("body", [{"agreed": False}, {"agreed": "true"}, {"agreed": 1}, {"other": True}])
def test_removal_needs_the_yes_from_the_window(ring, crypto, client, card, body):
    _switch_to_the_file(ring)
    S.set("com.harbor.assistant.mail", "a", "a newer one")
    assert _forget(client, **body).status_code == 400 and len(ring.items) == 3
    assert client.delete("/linux/secrets/keyring").status_code == 400 and len(ring.items) == 3


def test_no_tool_or_other_part_can_remove_old_values():
    """Only the route calls it. The route itself refuses the phone, a web page and a missing key:
    test_only_harbor_s_own_window_reaches_these_routes."""
    root = Path(S.__file__).resolve().parents[1]
    names = {str(path.relative_to(root)) for path in root.rglob("*.py")
             if "forget_keyring" in (text := path.read_text(encoding="utf-8")) or "secrets/keyring" in text}
    assert names == {"linux/secrets.py", "linux/features/security.py"}


def test_a_keyring_made_anew_is_not_taken_for_one_that_never_held_anything(ring, client):
    from service.linux.features import security
    assert S.status(fresh=True) == {"backend": "keyring", "state": "ready",
                                    "detail": "Passwords are kept in your desktop's keyring."}
    _save_three()
    assert "lost" not in S.status(fresh=True)
    ring.items.clear()                     # login.keyring was deleted; the desktop made a new one
    now = S.status(fresh=True)
    assert (now["state"], now["detail"], now["lost"]) == ("ready", S.EMPTIED, "yes")
    assert security.doctor()[0] == ("Passwords", "limited", S.EMPTIED)
    assert S.get("com.harbor.assistant.mail", "a") is None      # so the person can sign in again
    S.set("com.harbor.assistant.mail", "a", "invented-again")
    assert "lost" not in S.status(fresh=True)


def test_removing_the_last_password_yourself_is_not_a_loss(ring):
    _save_three()
    for item in list(ring.items):
        S.delete(item.attributes["service"], item.attributes["account"])
    assert not S._keyring_used() and "lost" not in S.status(fresh=True)


def test_a_deeply_nested_file_is_damaged_not_a_crash(no_ring, crypto):
    S.create_file(PASSPHRASE)
    for raw in (b"[" * 200_000, b'{"version":' * 100_000):
        S.file_path().write_bytes(raw)
        for call in (lambda: S.unlock(PASSPHRASE), lambda: S.get("a", "b"), lambda: S.set("a", "b", "c")):
            with pytest.raises(S.SecretsUnavailable) as caught:
                call()
            assert str(caught.value) == S.DAMAGED
        assert S.status(fresh=True)["state"] == "unavailable"


def test_the_folder_is_synced_after_the_file_is_in_place(no_ring, crypto, monkeypatch):
    S.create_file(PASSPHRASE)
    synced, real = [], os.fsync

    def fsync(fd):
        info = os.fstat(fd)
        synced.append((stat.S_ISDIR(info.st_mode), info.st_ino, S.file_path().stat().st_ino))
        return real(fd)
    monkeypatch.setattr(os, "fsync", fsync)
    S.set("a", "b", "invented")
    folder, number, file_then = synced[-1]
    # The last sync is the folder's, and the new file was already there under its name.
    assert folder and number == S.data_dir().stat().st_ino and file_then == S.file_path().stat().st_ino


def test_a_box_belongs_to_the_header_it_was_written_under(no_ring, crypto):
    """The same box and key under another passphrase's header: each part is sound by itself."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    S.create_file(PASSPHRASE)
    S.set("a", "b", "invented")
    key, body, other = S._FILE._key, json.loads(S.file_path().read_bytes()), "another invented passphrase"
    salt, nonce = os.urandom(16), os.urandom(12)
    wrapped = AESGCM(S._passphrase_key(other.encode(), salt)).encrypt(nonce, key, S._FILE._header(salt))
    body |= {"salt": S._b64(salt), "wrap_nonce": S._b64(nonce), "wrapped": S._b64(wrapped)}
    S.file_path().write_text(json.dumps(body))
    S.lock()
    with pytest.raises(S.SecretsUnavailable) as caught:
        S.unlock(other)
    assert str(caught.value) == S.DAMAGED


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



def test_the_feature_names_each_of_its_sentences_once():
    import ast
    from service.linux.features import security
    tree = ast.parse(Path(security.__file__).read_text(encoding="utf-8"))
    names = [target.id for node in tree.body if isinstance(node, ast.Assign)
             for target in node.targets if isinstance(target, ast.Name)]
    assert len(names) == len(set(names)), sorted({name for name in names if names.count(name) > 1})
