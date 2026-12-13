"""The phone gateway on Linux, over the service's own phone socket
(service/linux/phone_socket.py): the gateway checks whose program answers before it sends a
byte, reaches the real service there with its own key, and the phone area (Settings, doctor,
Reset Harbor) keeps the socket open exactly while a phone is paired.

Sockets live in a short private folder under /tmp; phones, codes and keys are invented; no
program is run and nothing under the real home is touched. On a Mac the peer's uid is read
with LOCAL_PEERCRED, so the kernel's own answer is used there too.
"""
from __future__ import annotations

import asyncio
import importlib.machinery
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import types
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from service import hostplatform
from service.linux import phone_socket
from service.phone_gateway import backend, connection, linux_setup, qr, unit
from service.phone_gateway.app import create_app
from service.phone_gateway.store import new_token
from tests.linux.foundation.test_phone_socket import KEY, phone_service  # noqa: F401 - the fixture
from tests.test_linux_transport import folder  # noqa: F401 - the fixture: a short folder for sockets

try:
    from service.setup import connections           # the Settings screens' part
except ImportError:
    connections = None
needs_screens = pytest.mark.skipif(connections is None, reason="this build has no account screens yet")

LINUX = sys.platform.startswith("linux")
SECRET = "harbor://pair?token=invented-secret"


def _mac_peer_uid(sock: socket.socket) -> int:
    """LOCAL_PEERCRED (SOL_LOCAL 0, option 1): struct xucred, whose second field is the uid."""
    raw = sock.getsockopt(0, 1, 76)
    return struct.unpack_from("=II", raw)[1]


@pytest.fixture
def run(monkeypatch):
    """Linux, with the phone's socket placed in a short private runtime folder."""
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(backend, "LINUX_HAS_SOCKET", True)
    if not LINUX:
        monkeypatch.setattr(phone_socket, "peer_uid", _mac_peer_uid)
    try:
        holder = tempfile.TemporaryDirectory(prefix="hl-", dir="/tmp")     # short: a socket's name has a limit
    except OSError:
        pytest.skip("needs a short folder for sockets under /tmp (refused by this sandbox)")
    with holder as made:
        os.chmod(made, 0o700)
        here = Path(os.path.realpath(made))
        monkeypatch.setenv("XDG_RUNTIME_DIR", os.fspath(here))
        monkeypatch.setenv("XDG_STATE_HOME", os.fspath(here / "state"))
        yield here


class Listener:
    """A program on the phone's socket that records every byte it is sent and answers 200."""

    def __init__(self, where: Path):
        self.where, self.heard = where, b""

    async def __aenter__(self):
        async def answer(reader, writer):
            try:
                self.heard += await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                             b"Content-Length: 2\r\nConnection: close\r\n\r\n{}")
                await writer.drain()
            except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError):
                pass
            finally:
                writer.close()
        phone_socket.make_folder()
        self.server = await asyncio.start_unix_server(answer, path=os.fspath(self.where))
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        await self.server.wait_closed()


def ask(transport: httpx.AsyncBaseTransport, path: str = "/mode") -> httpx.Response:
    async def go():
        async with httpx.AsyncClient(base_url="http://127.0.0.1:8765", transport=transport,
                                     headers={"X-Harbor-Gateway-Key": KEY}, trust_env=False) as client:
            return await client.get(path)
    return asyncio.run(go())


# -- whose program answers ---------------------------------------------------------------------

def test_this_persons_harbor_is_sent_the_request_and_its_key(run):
    where = phone_socket.path()

    async def go():
        async with Listener(where) as heard:
            async with httpx.AsyncClient(base_url="http://127.0.0.1:8765", trust_env=False,
                                         transport=backend.CheckedUnixTransport(os.fspath(where)),
                                         headers={"X-Harbor-Gateway-Key": KEY}) as client:
                answer = await client.get("/mode")
            return answer, heard.heard
    answer, heard = asyncio.run(go())
    assert answer.status_code == 200 and KEY.encode() in heard and b"GET /mode" in heard


@pytest.mark.parametrize("peer", ["another account", "can't tell"])
def test_another_accounts_program_is_hung_up_on_before_a_byte_is_sent(run, monkeypatch, peer):
    """Even one that slipped in between the check of the folder and the connection."""
    def other(sock):
        if peer == "can't tell":
            raise OSError("no answer")
        return os.getuid() + 1
    monkeypatch.setattr(phone_socket, "peer_uid", other)
    where = phone_socket.path()

    async def go():
        async with Listener(where) as heard:
            transport = backend.CheckedUnixTransport(os.fspath(where))
            async with httpx.AsyncClient(base_url="http://127.0.0.1:8765", transport=transport,
                                         headers={"X-Harbor-Gateway-Key": KEY}, trust_env=False) as client:
                with pytest.raises(httpx.ConnectError) as refused:
                    await client.get("/mode")
            await asyncio.sleep(0.2)
            return str(refused.value), heard.heard
    said, heard = asyncio.run(go())
    assert said == backend.NOT_YOURS and heard == b""


# -- what is checked before connecting -----------------------------------------------------------

def test_only_harbors_phone_socket_is_ever_the_backend(run, tmp_path):
    own = backend.default_backend()
    assert own == "unix:" + os.fspath(run / "harbor-phone" / "phone.sock")
    assert backend.parse_backend(own).socket_path == os.fspath(phone_socket.path())
    for other in ("http://127.0.0.1:8765", "unix:" + os.fspath(run / "other.sock"),
                  "unix:" + os.fspath(tmp_path / "harbor-phone" / "phone.sock")):
        with pytest.raises(ValueError, match="only uses Harbor's own phone socket"):
            backend.parse_backend(other)


def test_harbor_not_running_waits_at_start_and_is_said_at_each_request(run):
    """No folder yet (a fresh login), then the folder with no socket (no phone wanted)."""
    path = os.fspath(phone_socket.path())
    create_app(state=run / "pg")                                   # allowed at start
    transport = backend.CheckedUnixTransport(path)
    with pytest.raises(httpx.ConnectError, match="isn't there"):
        ask(transport)
    phone_socket.make_folder()
    create_app(state=run / "pg")
    with pytest.raises(httpx.ConnectError, match="Harbor isn't running"):
        ask(transport)


@pytest.mark.parametrize("which", ["base", "socket's folder"])
def test_a_folder_others_can_change_is_refused_at_start_too(run, which):
    where = phone_socket.make_folder()
    changed = run if which == "base" else where.parent
    os.chmod(changed, 0o777 if which == "base" else 0o750)
    if which == "base":            # the runtime folder no longer counts as private: the state folder is used
        assert phone_socket.path() != where
        return
    with pytest.raises(ValueError, match="can be changed by other accounts"):
        create_app(state=run / "pg")
    with pytest.raises(httpx.ConnectError, match="can be changed by other accounts"):
        ask(backend.CheckedUnixTransport(os.fspath(where)))


def test_something_else_in_the_sockets_place_is_refused(run):
    where = phone_socket.make_folder()
    where.write_text("invented")
    with pytest.raises(ValueError, match="isn't Harbor's"):
        create_app(state=run / "pg")


# -- the real service ------------------------------------------------------------------------------

def test_the_gateway_reaches_the_real_service_on_its_socket(phone_service, monkeypatch):  # noqa: F811
    """The service (service/linux/serve.py, in a child process) opens the socket for a phone;
    the gateway's own transport sends its key there and gets only the routes it forwards."""
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(backend, "LINUX_HAS_SOCKET", True)
    if not LINUX:
        monkeypatch.setattr(phone_socket, "peer_uid", _mac_peer_uid)
    monkeypatch.setenv("XDG_RUNTIME_DIR", os.fspath(phone_service.where.parent.parent))
    assert phone_socket.path() == phone_service.where
    transport = backend.CheckedUnixTransport(os.fspath(phone_service.where))
    with pytest.raises(httpx.ConnectError, match="isn't there"):
        ask(transport)                                             # no phone wanted yet: no socket
    phone_service.card().request("POST", "/test/phone/1")
    assert ask(transport).json() == {"mode": "invented"}
    assert ask(transport, "/who").status_code == 403              # not a route it forwards

    app = create_app(state=phone_service.where.parent.parent / "pg", link_key=KEY, mac_name="Laptop")
    token = new_token()
    app.state.devices.add("Test phone", token)
    with TestClient(app) as client:
        hello = client.get("/phone/v1/hello", headers={"Authorization": f"Bearer {token}"}).json()
    assert hello["backend"]["reachable"] is True and hello["host_name"] == "Laptop"


# -- the phone area ---------------------------------------------------------------------------------

@pytest.fixture
def area(monkeypatch, tmp_path):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(backend, "LINUX_HAS_SOCKET", True)
    monkeypatch.setenv("HARBOR_HOME", os.fspath(tmp_path / "moe"))
    monkeypatch.setenv("XDG_CONFIG_HOME", os.fspath(tmp_path / "config"))
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("a real program was run"))
    from service.linux.features import phone
    return phone


def test_the_area_offers_the_model_nothing_and_is_found(area):
    from service.linux import capabilities
    assert area.AREA == "phone" and area.TOOLS == {} and area.tools() == {}
    capabilities.use_features(None)                     # the real files, found by name
    assert capabilities.features()["phone"] is area and "phone" not in capabilities.OWNERS


def test_doctor_says_how_many_phones_are_paired(area, monkeypatch):
    phones = []
    monkeypatch.setattr(linux_setup, "saved_devices", lambda: list(phones))
    assert area.doctor() == [("phone app", "ok", area.NONE_PAIRED)]
    phones += [{"id": "a"}, {"id": "b"}]
    assert area.doctor()[0][2].startswith("2 phones are paired.")

    def unreadable():
        raise OSError("invented")
    monkeypatch.setattr(linux_setup, "saved_devices", unreadable)
    assert area.doctor()[0][:2] == ("phone app", "limited")
    monkeypatch.setattr(backend, "LINUX_HAS_SOCKET", False)
    assert area.doctor() == [("phone app", "missing", backend.NOT_ON_LINUX)]


def test_doctor_only_looks(area, tmp_path):
    area.doctor()
    assert not (tmp_path / "moe").exists()


def test_start_offers_the_phone_in_settings_and_watches_the_socket(area, monkeypatch):
    from service.linux import capabilities
    started, offered = [], []
    monkeypatch.setattr(capabilities, "background", lambda work, name: (started.append(name), work.close()))
    monkeypatch.setattr(connection, "register", lambda: offered.append(True))
    area.start(None)
    assert started == ["phone-socket"] and offered == [True]


def test_reset_harbor_stops_and_removes_the_unit(area, monkeypatch):
    calls = []
    monkeypatch.setattr(unit, "systemd_available", lambda: True)
    monkeypatch.setattr(unit, "_systemctl", lambda *args, timeout=20.0: calls.append(args) or (0, ""))
    assert area.forget() == [] and calls == []                     # nothing installed: nothing run
    unit.unit_path().parent.mkdir(parents=True)
    unit.unit_path().write_text("[Unit]\n")
    assert area.forget() == [] and not unit.is_installed()
    assert ("disable", "--now", unit.UNIT_NAME) in calls
    unit.unit_path().write_text("[Unit]\n")
    monkeypatch.setattr(unit, "_systemctl", lambda *args, timeout=20.0: (1, "Failed to connect to bus"))
    said = area.forget()
    assert len(said) == 1 and "systemd user session" in said[0] and unit.is_installed()


# -- pairing in Settings, and the socket wanted while a phone is paired -----------------------------

@pytest.fixture
def screens(area, monkeypatch):
    if connections is None:
        pytest.skip("this build has no account screens yet")
    monkeypatch.setattr(connections, "_KINDS", {})
    done = []
    monkeypatch.setattr(linux_setup, "saved_devices", lambda: [
        {"id": "d1", "name": "Old phone", "last_seen": None, "waiting": True, "unused_90_days": False}])
    monkeypatch.setattr(linux_setup, "revoke", lambda i: done.append(("revoke", i)))
    monkeypatch.setattr(linux_setup, "start_pairing", lambda name: done.append(("pair", name)) or {
        "url": SECRET, "expires_in": 600, "device_id": "d2", "name": name, "service": "", "service_ok": True})
    monkeypatch.setattr(connection, "keep_port", _nothing)
    connection.register()
    return done


async def _nothing():
    return None


def start(kind, values=None, account=None):
    return asyncio.run(connections.start(kind, values or {}, account))


def test_pairing_shows_a_code_and_keeps_its_secret_out_of_the_words(screens, monkeypatch):
    monkeypatch.setattr(qr, "matrix_text", lambda text: "10\n01")
    result = start("harbor_phone", {"name": "My phone"})
    assert (result["state"], result["qr"], result["expires_in"]) == ("pair", "10\n01", 600)
    assert "invented-secret" not in json.dumps(result) and screens == [("pair", "My phone")]


def test_a_new_code_for_a_phone_replaces_the_old_one_only_once_it_exists(screens, monkeypatch):
    monkeypatch.setattr(qr, "matrix_text", lambda text: "1")
    start("harbor_phone", {"name": "My phone"}, "d1")
    assert screens == [("pair", "My phone"), ("revoke", "d1")]


def test_no_phone_is_paired_when_no_code_can_be_drawn(screens, monkeypatch):
    monkeypatch.setattr(qr, "matrix_text", lambda text: None)
    assert start("harbor_phone", {"name": "My phone"})["state"] == "retry" and screens == []
    monkeypatch.setattr(qr, "matrix_text", lambda text: None if text == SECRET else "1")
    assert start("harbor_phone", {"name": "My phone"})["state"] == "retry"
    assert screens == [("pair", "My phone"), ("revoke", "d2")]


@needs_screens
def test_the_code_is_a_real_qr_code(monkeypatch):
    pytest.importorskip("segno")
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)          # a Mac draws it with CoreImage instead
    rows = qr.matrix_text(SECRET).split("\n")
    assert len(rows) >= 21 and {len(r) for r in rows} == {len(rows)} and rows[0].startswith("1111111")


def _record_wanted(monkeypatch) -> list:
    import service.linux
    asked = []

    async def set_wanted(reason, on):
        asked.append((reason, on))
    port = types.ModuleType("service.linux.local_port")
    port.__spec__ = importlib.machinery.ModuleSpec("service.linux.local_port", None)
    port.set_wanted = set_wanted
    monkeypatch.setitem(sys.modules, "service.linux.local_port", port)
    monkeypatch.setattr(service.linux, "local_port", port, raising=False)
    return asked


def test_the_phone_socket_is_wanted_only_while_a_phone_is_paired(area, monkeypatch):
    asked, phones = _record_wanted(monkeypatch), [{"id": "a"}]
    monkeypatch.setattr(linux_setup, "saved_devices", lambda: list(phones))
    monkeypatch.setattr(linux_setup, "revoke", lambda device: phones.clear())
    asyncio.run(connection.keep_port())
    asyncio.run(connection.remove("a"))
    assert asked == [("phone", True), ("phone", False)]

    # A code that ran out with no phone closes it too, and nothing is asked while nothing changed.
    asked.clear()
    phones.append({"id": "b"})
    looks = []

    async def look(seconds):
        looks.append(seconds)
        if len(looks) == 2:
            phones.clear()
        if len(looks) == 4:
            raise asyncio.CancelledError
    monkeypatch.setattr(connection.asyncio, "sleep", look)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(connection.watch_port())
    assert asked == [("phone", True), ("phone", False)]


def test_a_build_without_the_socket_offers_no_phone_and_wants_no_socket(area, monkeypatch):
    monkeypatch.setattr(backend, "LINUX_HAS_SOCKET", False)
    asked = _record_wanted(monkeypatch)
    monkeypatch.setattr(linux_setup, "saved_devices", lambda: [{"id": "a"}])
    asyncio.run(connection.keep_port())
    assert asked == [("phone", False)]                  # even with a phone saved
    screens = types.ModuleType("service.setup.connections")
    screens.register = lambda kind: pytest.fail("the phone link was offered")
    monkeypatch.setitem(sys.modules, "service.setup.connections", screens)
    connection.register()


def _watch(monkeypatch, at_each_look) -> list:
    """Run the watcher; at_each_look(n) runs during its n-th wait and returns True to stop it."""
    looks = []

    async def look(seconds):
        looks.append(seconds)
        if at_each_look(len(looks)):
            raise asyncio.CancelledError
    monkeypatch.setattr(connection.asyncio, "sleep", look)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(connection.watch_port())
    return looks


def test_a_phone_removed_in_a_terminal_closes_the_socket_at_the_next_look(area, monkeypatch):
    """`python -m service.phone_gateway revoke` is another program: Harbor sees it at its next
    look, two seconds at most, not a minute later."""
    from service.phone_gateway import __main__ as cli
    from service.phone_gateway.store import DeviceStore, state_dir
    asked = _record_wanted(monkeypatch)
    phone = DeviceStore(state_dir()).add("Test phone", new_token())

    def at(n):
        if n == 1:
            assert asked == [("phone", True)]
            assert cli.main(["revoke", phone["id"]]) == 0
            return False
        assert asked == [("phone", True), ("phone", False)]
        return True
    looks = _watch(monkeypatch, at)
    assert looks == [connection._PORT_LOOK_S] * 2 and connection._PORT_LOOK_S <= 2


def test_a_code_that_runs_out_closes_the_socket_before_the_sweep(area, monkeypatch):
    from service.phone_gateway.store import DeviceStore, state_dir
    asked = _record_wanted(monkeypatch)
    clock = [1_000_000.0]
    monkeypatch.setattr(linux_setup, "_wall", lambda: clock[0])
    waiting = DeviceStore(state_dir()).add("Test phone", new_token())
    with linux_setup._locked() as directory:
        linux_setup._save_pending(directory, {waiting["id"]: clock[0] + linux_setup.PAIR_WINDOW_S})
    assert linux_setup.saved_devices()[0]["waiting"]

    def at(n):
        if n == 1:
            assert asked == [("phone", True)]           # the code is still good
            clock[0] += linux_setup.PAIR_WINDOW_S
            return False
        assert asked == [("phone", True), ("phone", False)]
        assert linux_setup.saved_devices()            # not swept yet, and closed anyway
        return True
    _watch(monkeypatch, at)
    asyncio.run(connection.keep_port())               # and asking again doesn't open it
    assert asked[-1] == ("phone", False)


# -- a socket swapped after a request that worked ------------------------------------------------

@pytest.mark.parametrize("swap", ["a plain file", "a folder others can open", "another account's program"])
def test_a_socket_swapped_after_a_good_request_is_refused_at_the_next(run, monkeypatch, swap):
    where = phone_socket.path()

    async def go():
        transport = backend.CheckedUnixTransport(os.fspath(where))
        async with httpx.AsyncClient(base_url="http://127.0.0.1:8765", transport=transport,
                                     headers={"X-Harbor-Gateway-Key": KEY}, trust_env=False) as client:
            async with Listener(where):
                assert (await client.get("/mode")).status_code == 200
            if swap == "a plain file":
                where.unlink(missing_ok=True)
                where.write_text("invented")
                stand_in = None
            else:
                stand_in = Listener(where)
                await stand_in.__aenter__()
                if swap == "a folder others can open":
                    os.chmod(where.parent, 0o755)
                else:
                    monkeypatch.setattr(phone_socket, "peer_uid", lambda sock: os.getuid() + 1)
            try:
                with pytest.raises(httpx.ConnectError) as refused:
                    await client.get("/mode")
                await asyncio.sleep(0.2)
                return str(refused.value), stand_in.heard if stand_in else b""
            finally:
                if stand_in:
                    await stand_in.__aexit__(None, None, None)
    said, heard = asyncio.run(go())
    assert heard == b""
    expected = {"a plain file": "isn't Harbor's", "a folder others can open": "can be changed by other accounts",
                "another account's program": backend.NOT_YOURS}[swap]
    assert expected in said
