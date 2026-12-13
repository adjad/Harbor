"""The phone gateway's own Unix socket (service/linux/phone_socket.py): where it is, what it
serves, and that nothing else can stand in for it.

The service here is the real entry point (service/linux/serve.py) in a child process, started
the way the card starts it (tests/test_linux_transport.py). On a Mac the peer's uid comes from a
Mac reader there, so everything but the kernel's own record is exercised. Every value is invented.
"""
from __future__ import annotations

import asyncio
import http.client
import os
import socket
import stat
import time
from pathlib import Path

import pytest

from service.linux import local_port, phone_socket, serve
from tests import test_linux_transport as transport
from tests.test_linux_transport import folder  # noqa: F401 - the fixture: a short folder for sockets

KEY = "e" * 64                      # an invented gateway link secret
PHONE_ROUTES = '''
@app.post("/test/phone/{on}")
async def phone(on: int):
    from service.linux import local_port
    return await local_port.set_wanted("phone", bool(on))

@app.get("/mode")
async def mode(): return {"mode": "invented"}
'''


# -- where it is -----------------------------------------------------------------------------

def test_the_runtime_folder_is_used_only_when_it_is_private_and_ours(tmp_path):
    run = tmp_path / "run"
    run.mkdir(mode=0o700)
    home = {"HOME": str(tmp_path / "home")}
    assert phone_socket.path({**home, "XDG_RUNTIME_DIR": str(run)}) == run / "harbor-phone" / "phone.sock"
    fallback = tmp_path / "home" / ".local" / "state" / "harbor" / "phone" / "phone.sock"
    for runtime in ("", "relative/run", str(tmp_path / "missing")):
        assert phone_socket.path({**home, "XDG_RUNTIME_DIR": runtime}) == fallback
    run.chmod(0o750)
    assert phone_socket.path({**home, "XDG_RUNTIME_DIR": str(run)}) == fallback
    assert phone_socket.path({**home, "XDG_STATE_HOME": "relative"}) == fallback
    assert phone_socket.path({**home, "XDG_STATE_HOME": str(tmp_path / "s")}) == (
        tmp_path / "s" / "harbor" / "phone" / "phone.sock")
    assert sorted(os.listdir(tmp_path)) == ["run"]          # asking makes nothing


def test_the_folder_is_made_private_whatever_the_umask(folder):
    environ = {"HOME": str(folder), "XDG_STATE_HOME": str(folder / "state")}
    old = os.umask(0o002)
    try:
        where = phone_socket.make_folder(environ)
    finally:
        os.umask(old)
    assert where == folder / "state" / "harbor" / "phone" / "phone.sock"
    for folder in (folder / "state", folder / "state" / "harbor", where.parent):
        assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert phone_socket.problem(environ) == "Harbor isn't running, or no phone is set up."


@pytest.mark.parametrize("which, mode", [("state", 0o775), ("harbor", 0o777), ("phone", 0o750)])
def test_a_folder_others_can_change_is_refused_and_left_as_it_is(folder, which, mode):
    environ = {"HOME": str(folder), "XDG_STATE_HOME": str(folder / "state")}
    phone_socket.make_folder(environ)
    folder = {"state": folder / "state", "harbor": folder / "state" / "harbor",
              "phone": folder / "state" / "harbor" / "phone"}[which]
    folder.chmod(mode)
    with pytest.raises(OSError) as refused:
        phone_socket.make_folder(environ)
    assert str(refused.value) == f"{folder} can be changed by other accounts. Close it with: chmod 700 {folder}"
    assert phone_socket.problem(environ) == str(refused.value)
    assert stat.S_IMODE(folder.stat().st_mode) == mode


def test_a_link_or_a_file_in_its_place_is_not_harbors(folder):
    environ = {"HOME": str(folder), "XDG_STATE_HOME": str(folder / "state")}
    where = phone_socket.make_folder(environ)
    where.write_text("invented")
    assert phone_socket.problem(environ) == f"{where} isn't Harbor's."
    where.unlink()
    elsewhere = folder / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    where.parent.rmdir()
    where.parent.symlink_to(elsewhere)
    assert phone_socket.problem(environ) == f"{where.parent} must be a folder of yours."


def test_a_path_too_long_for_a_socket_is_said_plainly(tmp_path):
    deep = tmp_path / ("d" * 120)
    assert phone_socket.problem({"XDG_STATE_HOME": str(deep)}).startswith("The path ")


def _names(where: Path) -> list[Path]:
    """The two socket names, in the order they are checked: the socket's own, then the spare
    (.<pid>.sock), which may be longer, shorter or the same length, by the pid's digits."""
    return [where, phone_socket.spare(where)]


def _state_of_length(folder: Path, length: int) -> Path:
    """An XDG_STATE_HOME whose longer socket name is exactly `length` bytes."""
    tail = max(len(os.fsencode(name)) for name in _names(Path("/x/harbor/phone/phone.sock"))) - len("/x")
    return folder / ("s" * (length - tail - len(os.fsencode(folder)) - 1))


@pytest.mark.parametrize("pid", [None, 7, 2425, 4194304])
def test_a_path_right_at_the_limit_works_and_one_more_byte_does_not(folder, monkeypatch, pid):
    if pid is not None:                         # 1, 4 and 7 digits: shorter, same, longer than phone.sock
        monkeypatch.setattr(phone_socket.os, "getpid", lambda: pid)
    at = _state_of_length(folder, phone_socket.PATH_LIMIT)
    environ = {"HOME": str(folder), "XDG_STATE_HOME": str(at)}
    where = phone_socket.make_folder(environ)
    assert max(len(os.fsencode(name)) for name in _names(where)) == phone_socket.PATH_LIMIT
    over = _state_of_length(folder, phone_socket.PATH_LIMIT + 1)
    with pytest.raises(OSError) as refused:
        phone_socket.make_folder({"HOME": str(folder), "XDG_STATE_HOME": str(over)})
    first = next(name for name in _names(over / "harbor" / "phone" / "phone.sock")
                 if len(os.fsencode(name)) > phone_socket.PATH_LIMIT)
    assert str(refused.value) == f"The path {first} is too long for a socket."
    assert not over.exists()                    # refused before anything was made


@pytest.mark.parametrize("which", ["base", "middle"])
def test_a_link_in_place_of_the_base_or_a_middle_folder_is_refused(folder, which):
    elsewhere = folder / "elsewhere"
    elsewhere.mkdir(mode=0o700)
    state = folder / "state"
    environ = {"HOME": str(folder), "XDG_STATE_HOME": str(state)}
    if which == "base":
        state.symlink_to(elsewhere)
        link = state
    else:
        state.mkdir(mode=0o700)
        (state / "harbor").symlink_to(elsewhere)
        link = state / "harbor"
    with pytest.raises(OSError) as refused:
        phone_socket.make_folder(environ)
    assert str(refused.value) == f"{link} must be a folder of yours."
    assert phone_socket.problem(environ) == str(refused.value)
    assert os.listdir(elsewhere) == []          # nothing was made through the link


def test_a_base_others_can_change_is_refused_before_anything_is_made_in_it(folder):
    state = folder / "state"
    state.mkdir()
    state.chmod(0o777)
    with pytest.raises(OSError, match="can be changed by other accounts"):
        phone_socket.make_folder({"HOME": str(folder), "XDG_STATE_HOME": str(state)})
    assert os.listdir(state) == []


# -- who may connect ---------------------------------------------------------------------------

def test_a_connection_from_another_account_is_refused(monkeypatch):
    left, right = socket.socketpair(socket.AF_UNIX)
    with left, right:
        monkeypatch.setattr(serve.peers, "peer_credentials", lambda sock: (4321, os.getuid()))
        assert serve._same_person(left)
        monkeypatch.setattr(serve.peers, "peer_credentials", lambda sock: (4321, os.getuid() + 1))
        assert not serve._same_person(left)

        def unreadable(sock):
            raise OSError("invented")
        monkeypatch.setattr(serve.peers, "peer_credentials", unreadable)
        assert not serve._same_person(left)


class _Transport:
    def __init__(self, sock):
        self.sock, self.aborted = sock, False

    def get_extra_info(self, name):
        return self.sock if name == "socket" else None

    def abort(self):
        self.aborted = True


def test_the_phone_protocol_itself_turns_away_another_account(monkeypatch):
    protocol = serve._server_classes().phone_protocol
    left, right = socket.socketpair(socket.AF_UNIX)
    with left, right:
        monkeypatch.setattr(serve.peers, "peer_credentials", lambda sock: (4321, os.getuid() + 1))
        made = protocol.__new__(protocol)       # turned away before anything of its own is set up
        transport = _Transport(left)
        made.connection_made(transport)
        assert transport.aborted and made._refused
        made.data_received(b"GET /mode HTTP/1.1\r\n\r\n")       # ignored, not parsed
        made.connection_lost(None)


# -- what it removes ---------------------------------------------------------------------------

def _socket_file(where: Path) -> Path:
    made = socket.socket(socket.AF_UNIX)
    made.bind(os.fspath(where))
    made.close()
    return where


def test_closing_leaves_a_socket_that_is_not_the_one_it_made(folder):
    where = _socket_file(folder / "phone.sock")
    info = os.lstat(where)
    serve._remove_ours(where, (os.fspath(where), info.st_dev, info.st_ino + 1))
    assert os.path.lexists(where)
    serve._remove_ours(where, (os.fspath(where), info.st_dev, info.st_ino))
    assert not os.path.lexists(where)


def test_a_socket_of_another_account_or_still_answering_is_left_alone(folder, monkeypatch):
    where = _socket_file(folder / "phone.sock")
    real = os.lstat

    def foreign(name, *a, **kw):
        info = real(name, *a, **kw)
        if os.fspath(name) == os.fspath(where):
            return os.stat_result((info.st_mode, info.st_ino, info.st_dev, info.st_nlink, os.getuid() + 1,
                                   info.st_gid, info.st_size, info.st_atime, info.st_mtime, info.st_ctime))
        return info
    monkeypatch.setattr(serve.os, "lstat", foreign)
    with pytest.raises(OSError, match="isn't Harbor's"):
        serve._remove_stale(where)
    monkeypatch.setattr(serve.os, "lstat", real)
    assert os.path.lexists(where)
    where.unlink()
    live = socket.socket(socket.AF_UNIX)
    live.bind(os.fspath(where))
    live.listen(1)
    with live:
        with pytest.raises(OSError, match="Another Harbor is answering"):
            serve._remove_stale(where)
        assert os.path.lexists(where)
    serve._remove_stale(where)                  # nobody answers now: left behind, removed
    assert not os.path.lexists(where)


def test_the_spare_is_born_private_whatever_the_umask(folder):
    old = os.umask(0o000)
    try:
        made = socket.socket(socket.AF_UNIX)
        with made:
            serve._bind_private(made, folder / ".1.sock")
        assert stat.S_IMODE(os.lstat(folder / ".1.sock").st_mode) & 0o177 == 0
    finally:
        os.umask(old)
    assert os.umask(old) == old                 # the process's own umask is put back


# -- the local port's switch -------------------------------------------------------------------

class Fake:
    def __init__(self, fail: OSError | None = None):
        self.port, self.phone, self.fail = None, False, fail

    def port_open(self): return self.port
    async def open_port(self, port): self.port = port
    async def close_port(self): self.port = None
    def phone_open(self): return self.phone

    async def open_phone(self):
        if self.fail:
            raise self.fail
        self.phone = True

    async def close_phone(self): self.phone = False


def test_a_phone_opens_its_socket_and_never_the_port(tmp_path, monkeypatch):
    monkeypatch.setattr(local_port, "_file", lambda: tmp_path / "port.json")
    monkeypatch.setattr("service.identity.is_sandbox", lambda: False)

    async def run():
        fake = Fake()
        await local_port.bind(fake)
        said = await local_port.set_wanted("phone", True)
        assert (said["phone_socket"], said["listening"], fake.port, said["problem"]) == (True, False, None, "")
        said = await local_port.set_wanted("developer", True)
        assert (said["phone_socket"], said["listening"], fake.port) == (True, True, 8765)
        said = await local_port.set_wanted("phone", False)
        assert (said["phone_socket"], said["listening"]) == (False, True)
        await local_port.set_wanted("developer", False)
        refused = Fake(OSError(f"{tmp_path} can be changed by other accounts. Close it with: chmod 700 {tmp_path}"))
        await local_port.bind(refused)
        said = await local_port.set_wanted("phone", True)
        assert said["problem"].startswith(f"{tmp_path} can be changed") and not said["phone_socket"]
        await local_port.bind(Fake(OSError(98, "invented")))
        assert local_port.status()["problem"] == local_port.NO_PHONE
        monkeypatch.setattr("service.identity.is_sandbox", lambda: True)
        other = Fake()
        await local_port.bind(other)
        assert local_port.status()["problem"] == local_port.NO_PHONE_HERE and not other.phone
        await local_port.bind(None)
        assert (await local_port.set_wanted("phone", True))["problem"] == local_port.NO_PHONE

    asyncio.run(run())


# -- the real service --------------------------------------------------------------------------

class Over(http.client.HTTPConnection):
    """HTTP over a Unix socket, as the gateway will speak it."""

    def __init__(self, path: Path):
        super().__init__("127.0.0.1", 8765, timeout=10)
        self.where = os.fspath(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(10)
        self.sock.connect(self.where)


def ask(where: Path, method: str, url: str, headers: dict | None = None, body: bytes = b"{}") -> tuple[int, str]:
    conn = Over(where)
    try:
        conn.request(method, url, body=body if method == "POST" else None,
                     headers={"Content-Type": "application/json", **(headers or {})})
        answer = conn.getresponse()
        return answer.status, answer.read().decode()
    finally:
        conn.close()


@pytest.fixture
def phone_service(folder, monkeypatch):
    monkeypatch.setattr(transport, "TINY", transport.TINY + PHONE_ROUTES)
    run = folder / "run"
    run.mkdir(mode=0o700)
    home = folder / ".moe"                  # the real data folder of this invented home
    home.mkdir(mode=0o700)
    (home / "phone_gateway").mkdir(mode=0o700)
    secret = home / "phone_gateway" / "gateway-link.key"
    secret.write_text(KEY)
    secret.chmod(0o600)
    made = transport.Service(folder, env={"HARBOR_HOME": str(home), "XDG_RUNTIME_DIR": str(run)})
    made.where = run / "harbor-phone" / "phone.sock"
    try:
        yield made.ready()
    finally:
        made.stop()


def test_the_socket_is_there_only_while_a_phone_is_wanted(phone_service):
    card, where = phone_service.card(), phone_service.where
    assert not os.path.lexists(where)
    status, said = card.request("POST", "/test/phone/1")
    assert status == 200 and said["phone_socket"] and not said["listening"] and said["problem"] == "", said
    assert stat.S_ISSOCK(os.lstat(where).st_mode) and stat.S_IMODE(os.lstat(where).st_mode) == 0o600
    assert stat.S_IMODE(where.parent.stat().st_mode) == 0o700
    assert sorted(os.listdir(where.parent)) == ["phone.sock"]
    held = socket.socket(socket.AF_UNIX)
    held.connect(os.fspath(where))
    time.sleep(0.3)
    assert card.request("POST", "/test/phone/0")[1]["phone_socket"] is False
    held.settimeout(5)
    try:
        assert held.recv(1) == b""                  # closing it also ends what was open
    except ConnectionError:
        pass
    held.close()
    assert not os.path.lexists(where)


def test_the_gateway_gets_its_routes_and_nothing_the_card_may_do(phone_service):
    card, where = phone_service.card(), phone_service.where
    card.request("POST", "/test/phone/1")
    assert ask(where, "GET", "/mode", {"X-Harbor-Gateway-Key": KEY})[0] == 200
    assert ask(where, "GET", "/who", {"X-Harbor-Gateway-Key": KEY})[0] == 403         # not a route it forwards
    assert ask(where, "GET", "/mode")[0] == 403
    assert ask(where, "GET", "/mode", {"X-Harbor-Gateway-Key": "f" * 64})[0] == 403
    status, body = ask(where, "GET", "/who", {"X-Harbor-App-Key": phone_service.key})
    assert status == 200 and '"shell":false' in body.replace(" ", "")              # never the card's mark
    assert ask(where, "POST", "/assistant/reset_harbor", {"X-Harbor-App-Key": phone_service.key})[0] == 403
    # A well-formed request to open the port: only the card may, so it is refused for what it is.
    assert ask(where, "POST", "/linux/local_port", {"X-Harbor-App-Key": phone_service.key},
               b'{"on": true}')[0] == 403
    assert not card.request("GET", "/linux/local_port")[1]["listening"]


def test_a_socket_left_behind_is_replaced_and_anything_else_is_left_alone(phone_service):
    card, where = phone_service.card(), phone_service.where
    card.request("POST", "/test/phone/1")
    card.request("POST", "/test/phone/0")
    where.parent.mkdir(mode=0o700, exist_ok=True)
    stale = socket.socket(socket.AF_UNIX)
    stale.bind(os.fspath(where))                    # a Harbor that ended without closing it
    stale.close()
    assert card.request("POST", "/test/phone/1")[1]["phone_socket"] is True
    assert ask(where, "GET", "/mode", {"X-Harbor-Gateway-Key": KEY})[0] == 200
    card.request("POST", "/test/phone/0")
    where.write_text("invented")
    said = card.request("POST", "/test/phone/1")[1]
    assert not said["phone_socket"] and said["problem"] == f"Something that isn't Harbor's is at {where}."
    assert where.read_text() == "invented"
