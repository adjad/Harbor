"""The real SecretStorage library against a small scripted session bus.

What matters is which failures count as "there is no keyring": only then may the encrypted
file be offered, because from then on it hides whatever a keyring holds. The bus here is a
socket in a temporary folder. Every value is invented.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import socket
import tempfile
import threading
import time
from pathlib import Path

import pytest

from service.linux import secrets as S

# Test by test, not the whole file: Simulation QA counts a file with no tests as failed.
pytestmark = pytest.mark.skipif(
    any(importlib.util.find_spec(name) is None for name in ("jeepney", "secretstorage")),
    reason="jeepney and secretstorage are in the Linux lock only")

PASSPHRASE = "seven invented words for a test"
SECRETS = "org.freedesktop.secrets"
ERROR = "org.freedesktop.DBus.Error."


class Bus:
    """Answers the bus's own calls, and the keyring's with one scripted reply."""

    def __init__(self, path: Path, *, silent_at: str = "", owner: bool = True, startable: bool = False,
                 keyring: str = ""):
        self.silent_at, self.owner, self.startable, self.keyring = silent_at, owner, startable, keyring
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(str(path))
        self.server.listen(4)
        self.open: list[socket.socket] = []
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        for each in (self.server, *self.open):
            each.close()

    def _accept(self):
        while True:
            try:
                peer, _ = self.server.accept()
            except OSError:
                return
            self.open.append(peer)
            threading.Thread(target=self._serve, args=(peer,), daemon=True).start()

    def _serve(self, peer):
        try:
            self._talk(peer)
        except OSError:
            pass

    def _talk(self, peer):
        from jeepney import HeaderFields, Parser, new_error, new_method_return
        if self.silent_at == "sign-in":
            return
        seen = b""
        while b"BEGIN\r\n" not in seen:
            if not (got := peer.recv(1024)):
                return
            seen += got
            if b"AUTH" in got:
                peer.sendall(b"OK 0123456789abcdef0123456789abcdef\r\n")
        parser, serial = Parser(), 0
        parser.add_data(seen.split(b"BEGIN\r\n", 1)[1])
        while True:
            while (message := parser.get_next_message()) is not None:
                name = message.header.fields[HeaderFields.member]
                if name == self.silent_at:
                    return
                serial += 1
                answers = {"Hello": ("s", (":1.5",)), "AddMatch": ("", ()), "NameHasOwner": ("b", (self.owner,)),
                           "ListActivatableNames": ("as", ([SECRETS] if self.startable else [],))}
                if name in answers:
                    reply = new_method_return(message, *answers[name])
                elif self.keyring == "dies":
                    peer.shutdown(socket.SHUT_RDWR)
                    return
                else:
                    reply = new_error(message, ERROR + self.keyring, "s", ("invented",))
                peer.sendall(reply.serialise(serial))
            if not (got := peer.recv(4096)):
                return
            parser.add_data(got)


def _refusal() -> str | None:
    """Why this machine's sandbox won't let a test make a socket in /tmp, or None."""
    try:
        with tempfile.TemporaryDirectory(prefix="hb-", dir="/tmp") as folder, \
                socket.socket(socket.AF_UNIX) as probe:
            probe.bind(folder + "/s")
    except OSError:
        return "needs a Unix socket in /tmp (refused by this sandbox)"
    return None


@pytest.fixture
def bus(monkeypatch, tmp_path):
    if os.path.isdir("/tmp") and (why := _refusal()):
        pytest.skip(why)
    folder = Path(tempfile.mkdtemp(prefix="hb", dir="/tmp" if os.path.isdir("/tmp") else None))
    path = folder / "bus"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={path}")
    monkeypatch.setattr(S, "CONNECT", S._connect)
    monkeypatch.delattr(socket, "SCM_CREDS", raising=False)      # so a Mac signs in as Linux does
    monkeypatch.setattr(S, "_KEYRING", S._Keyring())
    monkeypatch.setattr(S, "_FILE", S._File())
    monkeypatch.setattr(S, "_status", None)
    monkeypatch.setattr(S, "_SCRYPT", {"n": 2 ** 10, "r": 8, "p": 1})
    started: list[Bus] = []

    def start(**script) -> Bus:
        started.append(Bus(path, **script))
        return started[-1]
    yield start
    for each in started:
        each.close()
    shutil.rmtree(folder)


def _state():
    return S.status(fresh=True)["state"]


def _never_offers_the_file():
    assert S.status(fresh=True) == {"backend": "keyring", "state": "unavailable", "detail": S.KEYRING_SILENT}
    with pytest.raises(S.SecretsUnavailable):
        S.create_file(PASSPHRASE)
    with pytest.raises(S.SecretsUnavailable) as caught:
        S.get("s", "a")
    assert not isinstance(caught.value, S.NoKeyring)
    assert not S.file_path().exists()


@pytest.mark.parametrize("script", [
    {"keyring": "NoReply"}, {"keyring": "ServiceUnknown"}, {"keyring": "dies"}, {"keyring": "AccessDenied"},
    {"owner": False, "startable": True, "keyring": "Spawn.ExecFailed"}], ids=str)
def test_a_keyring_that_fails_is_not_a_missing_one(bus, script):
    bus(**script)
    _never_offers_the_file()


def test_the_librarys_own_error_types_are_the_ones_tested(bus):
    """Each is what SecretStorage raises for a keyring that failed, not for a missing one."""
    import secretstorage
    bus(keyring="Spawn.ExecFailed")
    connection = S._connect(lambda sock: None)
    with pytest.raises(secretstorage.SecretServiceNotAvailableException):
        secretstorage.Collection(connection)
    connection.close()


def test_a_bus_that_says_nobody_provides_one_is_proof(bus):
    bus(owner=False)
    assert _state() == "setup"
    with pytest.raises(S.NoKeyring):
        S.get("s", "a")


def test_no_bus_is_proof(bus, monkeypatch):
    assert _state() == "setup"                      # an address, and no socket there
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS")
    assert _state() == "setup"                      # no address, no usual place


def test_the_bus_is_found_in_its_usual_place(bus, monkeypatch):
    bus(keyring="NoReply")
    monkeypatch.setenv("XDG_RUNTIME_DIR", os.path.dirname(os.environ["DBUS_SESSION_BUS_ADDRESS"][10:]))
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS")
    _never_offers_the_file()


def test_a_bus_nobody_listens_on_is_not_proof(bus):
    bus().server.close()                            # the socket's file stays: connection refused
    _never_offers_the_file()


def test_an_address_that_makes_no_sense_is_not_proof(bus, monkeypatch):
    for address in ("nonsense", "tcp:host=localhost,port=1"):
        monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", address)
        _never_offers_the_file()


@pytest.mark.parametrize("where", ["sign-in", "Hello", "AddMatch", "NameHasOwner", "Get"])
def test_every_wait_has_a_limit(bus, monkeypatch, where):
    bus(silent_at=where)
    monkeypatch.setattr(S, "CALL_S", 0.3)
    began = time.monotonic()
    with pytest.raises(S.SecretsUnavailable) as caught:
        S.get("s", "a")
    assert str(caught.value) == S.KEYRING_SILENT and time.monotonic() - began < 3
