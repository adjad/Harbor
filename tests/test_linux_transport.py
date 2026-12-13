"""The Unix socket between Harbor's card and its service: who is served, what only the card
may do, when the local port is open, and that the service ends with the card.

The service here is the real entry point (service/linux/serve.py), frame reader and request
guards around a tiny app, in a child process this test starts the way the card does. On
Linux the kernel's own records are used. On a Mac the same tests run with a Mac reader of the
peer's pid and an invented start time, so everything but /proc and prctl is exercised.
"""
from __future__ import annotations

import asyncio
import errno
import fcntl
import json
import os
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

import pytest

from service import credential_pipe, hostplatform, parent_watch
from service.linux import data_lock, local_port, peers

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "linux"))
from harbor_shell import client, launcher  # noqa: E402
from harbor_shell.client import Client  # noqa: E402

LINUX = sys.platform.startswith("linux")
if not LINUX:
    client.peer_of = lambda sock: (struct.unpack("=i", sock.getsockopt(0, 2, 4))[0], os.getuid())   # LOCAL_PEERPID
BOOT = "00000000-1111-2222-3333-444444444444"
ME = peers.ShellIdentity(os.getpid(), 4242, BOOT)

HOST = r'''
import os, struct, sys
sys.path.insert(0, %(root)r)
from service import hostplatform
hostplatform.IS_LINUX = True
from service.linux import peers, serve
if not sys.platform.startswith("linux"):
    def peer_credentials(sock):
        import socket
        dup = socket.socket(fileno=os.dup(sock.fileno()))
        try:
            return struct.unpack("=i", dup.getsockopt(0, 2, 4))[0], os.getuid()      # LOCAL_PEERPID
        finally:
            dup.close()
    peers.peer_credentials = peer_credentials
    serve._listening = lambda sock: True                   # a Mac can't say
    peers.start_ticks = lambda pid, proc=None: 4242
    peers.boot_id = lambda proc=None: "%(boot)s"
    peers.close_to_debuggers = peers.end_with_parent = lambda: None
build = serve.build_config
serve.build_config = lambda: build("tiny:app")
serve.main()
'''

TINY = r'''
import contextlib, os
from fastapi import FastAPI, Request, WebSocket
from service import credential_pipe, harbor_reset, parent_watch
from service.linux import api, peers
from service.local_http import AppKeyGuard, LocalOriginGuard
credential_pipe.consume("primary")

@contextlib.asynccontextmanager
async def life(app):
    parent_watch.start()
    yield

app = FastAPI(lifespan=life)
app.include_router(api.router)

@app.get("/health")
async def health(): return {"ok": True}

@app.get("/who")
async def who(request: Request):
    return {"shell": peers.is_shell(request), "client": request.client and request.client.host,
            "dumpable": peers._prctl(3, 0) if os.uname().sysname == "Linux" else 0}

@app.post("/assistant/reset_harbor")
async def reset(request: Request):
    harbor_reset.require_app_caller(request)
    return {"reached": True}

app.add_middleware(AppKeyGuard)
app.add_middleware(LocalOriginGuard)
'''


def _refusal() -> str | None:
    try:
        with tempfile.TemporaryDirectory(prefix="hb-", dir="/tmp") as folder, \
                socket.socket(socket.AF_UNIX) as probe:
            probe.bind(folder + "/s")
    except OSError:
        return "needs Unix sockets (refused by this sandbox)"
    return None


class Service:
    def __init__(self, folder: Path, *, shell=None, env=None, locks=()):
        self.home = folder / "data"
        self.home.mkdir(mode=0o700, exist_ok=True)
        (folder / "host.py").write_text(HOST % {"root": str(ROOT), "boot": BOOT})
        (folder / "tiny.py").write_text(TINY)
        listener, path = launcher.listening_socket(folder)
        self.key = "c" * 64
        read_end, write_end = os.pipe()
        info = os.fstat(read_end)
        self.log = folder / "log"
        environ = {"PATH": os.environ["PATH"], "HOME": str(folder), "HARBOR_HOME": str(self.home),
                   "PYTHONPATH": str(folder), "PYTHONDONTWRITEBYTECODE": "1",
                   "HARBOR_LAUNCH_NONCE": "d" * 32, "HARBOR_CREDENTIAL_PIPE": f"v1:{info.st_dev}:{info.st_ino}",
                   **(env or {})}
        with open(self.log, "wb") as sink, listener:
            self.child = subprocess.Popen([sys.executable, str(folder / "host.py"), "--fd", str(listener.fileno()),
                                           *(["--data-lock-fd", str(locks[0])] if locks else [])],
                                          stdin=read_end, stdout=sink, stderr=sink, env=environ, cwd=ROOT,
                                          pass_fds=(listener.fileno(), *locks))
        self.address = client.ServiceAddress(path, self.child)      # the card checks who answers
        os.close(read_end)
        own = launcher.own_identity() if LINUX else (os.getpid(), 4242, BOOT)
        os.write(write_end, launcher.credential_frame(pid=self.child.pid, app_key=self.key, generation="absent",
                                                      shell=shell or own))
        os.close(write_end)

    def card(self, key=True) -> Client:
        return Client(self.address, self.key if key else None)

    def ready(self) -> "Service":
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            assert self.child.poll() is None, self.log.read_text()
            try:
                if self.card().request("GET", "/health", timeout=5)[0] == 200:
                    return self
            except OSError:
                pass
            time.sleep(0.1)
        raise AssertionError(self.log.read_text())

    def stop(self) -> None:
        if self.child.poll() is None:
            self.child.kill()
        self.child.wait()


@pytest.fixture
def folder():
    reason = _refusal()
    if reason:
        pytest.skip(reason)
    with tempfile.TemporaryDirectory(prefix="hb-", dir="/tmp") as name:     # short: a socket's name has a limit
        yield Path(name).resolve()


@pytest.fixture
def service(folder):
    made = Service(folder, env={"HARBOR_LOCAL_PORT": str(launcher.free_port())})
    try:
        yield made.ready()
    finally:
        made.stop()


ASK_AS_ANOTHER = """
import sys
sys.path.insert(0, %r)
from harbor_shell.client import Client
try:
    print(Client(sys.argv[1], sys.argv[2]).request("GET", sys.argv[3], timeout=5))
except OSError as error:
    print("closed", type(error).__name__)
"""


def _another_program(service: Service, path: str) -> str:
    done = subprocess.run([sys.executable, "-c", ASK_AS_ANOTHER % str(ROOT / "linux"), os.fspath(service.address),
                           service.key, path], capture_output=True, text=True, timeout=30)
    return done.stdout.strip()


# -- who is served -----------------------------------------------------------------------------

def test_the_card_is_served_and_marked(service):
    status, body = service.card().request("GET", "/who")
    assert (status, body) == (200, {"shell": True, "client": None, "dumpable": 0})


def test_another_program_of_the_same_person_is_closed_unanswered_even_with_the_key(service):
    for path in ("/who", "/health"):
        assert _another_program(service, path).startswith("closed"), path
    assert service.card().request("GET", "/who")[1]["shell"] is True      # and the card still works


def test_the_card_still_needs_the_app_key(service):
    assert service.card(key=False).request("GET", "/who")[0] == 403


def test_only_the_card_may_reset(service):
    body = {"confirm": "reset harbor"}
    assert service.card().request("POST", "/assistant/reset_harbor", body) == (200, {"reached": True})


def test_a_frame_naming_another_process_never_serves(folder):
    own = launcher.own_identity() if LINUX else (os.getpid(), 4242, BOOT)
    for wrong in ((own[0] + 1, own[1], own[2]), (own[0], own[1] + 1, own[2]),
                  (own[0], own[1], "99999999-1111-2222-3333-444444444444")):
        made = Service(folder, shell=wrong)
        try:
            assert made.child.wait(60) == 78, made.log.read_text()
            assert "no longer running" in made.log.read_text()
        finally:
            made.stop()


def test_a_card_hidden_in_proc_is_still_known_as_the_parent(monkeypatch):
    """/proc mounted with hidepid: the card, closed to debuggers, has no entry to read."""
    monkeypatch.setattr(peers, "boot_id", lambda proc=None: BOOT)
    parents = []
    monkeypatch.setattr(peers.os, "getppid", lambda: parents.pop(0))
    monkeypatch.setattr(peers, "start_ticks", lambda pid, proc=None: None)
    for seen, known in (([ME.pid, ME.pid], True), ([1], False),
                        ([ME.pid, 1], False)):          # it ended while we looked
        parents[:] = seen
        assert peers.is_parent(ME) is known, seen
    monkeypatch.setattr(peers, "start_ticks", lambda pid, proc=None: ME.start + 1)
    parents[:] = [ME.pid, ME.pid]
    assert peers.is_parent(ME) is False                 # readable and different is still refused


# -- one service per data folder ---------------------------------------------------------------

def test_the_service_never_runs_beside_another_harbor_on_the_same_data(folder, tmp_path):
    lock = os.open(data_lock.lock_path(folder / "data"), os.O_RDWR | os.O_CREAT, 0o600)
    other = os.open(tmp_path / "other", os.O_RDWR | os.O_CREAT, 0o600)
    stranger = os.open(data_lock.lock_path(folder / "data"), os.O_RDWR)
    fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        for locks, reason in (((), "another Harbor"),           # started by hand
                              ((other,), "not given the lock"), # some other file's
                              ((stranger,), "not given the lock")):     # the file, but not the one who holds it
            made = Service(folder, locks=locks)
            try:
                assert made.child.wait(60) == 78 and reason in made.log.read_text(), made.log.read_text()
            finally:
                made.stop()
        made = Service(folder, locks=(lock,))
        try:
            made.ready()
        finally:
            made.stop()
    finally:
        for fd in (lock, other, stranger):
            os.close(fd)


def test_nothing_the_service_runs_inherits_the_data_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(data_lock, "_home", lambda: tmp_path / "data")
    monkeypatch.setattr(data_lock, "_held", {})
    fd = os.open(data_lock.lock_path(tmp_path / "data"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        os.set_inheritable(fd, True)            # as the card hands it over
        data_lock.adopt(fd)
        # close_fds=False: only the descriptor's own flag keeps it from the child.
        child = subprocess.run([sys.executable, "-c", "import os, sys; os.fstat(int(sys.argv[1]))", str(fd)],
                               close_fds=False, capture_output=True, text=True)
        assert "Bad file descriptor" in child.stderr
    finally:
        os.close(fd)


# -- the daily workspace ------------------------------------------------------------------------

@pytest.mark.parametrize("linux,from_card,headers,allowed", [
    (True, True, {}, True),
    (True, False, {}, False),                                           # on the socket, but not the card
    (False, True, {}, False),                                           # a Mac has no such mark
    (True, True, {"origin": "http://invented.example"}, False),         # the card's mark excuses nothing else
])
def test_workspace_changes_are_taken_from_the_card_over_the_socket(monkeypatch, linux, from_card, headers, allowed):
    from fastapi import HTTPException, Request
    from service.assistant.daily_workspace_api import require_workspace_mutation
    monkeypatch.setattr(hostplatform, "IS_LINUX", linux)
    monkeypatch.setattr(peers, "is_parent", lambda shell: shell == ME)
    scope = {"type": "http", "method": "POST", "scheme": "http", "path": "/workspace/x", "query_string": b"",
             "server": ("127.0.0.1", 8765), "client": None,          # a Unix connection has no address
             "headers": [(k.encode(), v.encode()) for k, v in {"host": "127.0.0.1:8765", **headers}.items()]}
    if from_card:
        scope[peers.SCOPE_KEY] = ME
    if allowed:
        asyncio.run(require_workspace_mutation(Request(scope)))
    else:
        with pytest.raises(HTTPException) as refused:
            asyncio.run(require_workspace_mutation(Request(scope)))
        assert refused.value.status_code == 403


# -- the local port ----------------------------------------------------------------------------

def test_the_port_is_closed_until_the_card_opens_it_and_never_speaks_for_the_card(service):
    card = service.card()
    port = card.request("GET", "/linux/local_port")[1]["port"]
    with pytest.raises(OSError):
        Client(port, service.key).request("GET", "/health", timeout=2)

    assert card.request("POST", "/linux/local_port", {"on": True})[1]["listening"] is True
    over_port = Client(port, service.key)
    assert over_port.request("GET", "/who")[1]["shell"] is False
    assert over_port.request("POST", "/assistant/reset_harbor", {"confirm": "reset harbor"})[0] == 403
    assert over_port.request("POST", "/linux/local_port", {"on": True})[0] == 403
    assert Client(port, None).request("GET", "/who")[0] == 403

    held = socket.create_connection(("127.0.0.1", port), timeout=5)
    time.sleep(0.3)
    assert card.request("POST", "/linux/local_port", {"on": False})[1]["listening"] is False
    held.settimeout(5)
    try:
        assert held.recv(1) == b""          # closing it also ends what was open
    except ConnectionError:
        pass
    held.close()
    with pytest.raises(OSError):
        Client(port, service.key).request("GET", "/health", timeout=2)


def test_the_choice_is_kept_and_a_damaged_file_means_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(local_port, "_file", lambda: tmp_path / "port.json")

    class Fake:
        port = None
        taken = False
        phone = False
        def port_open(self): return self.port
        async def open_port(self, port):
            if self.taken:
                raise OSError(errno.EADDRINUSE, "in use")
            self.port = port
        async def close_port(self): self.port = None
        def phone_open(self): return self.phone
        async def open_phone(self): self.phone = True
        async def close_phone(self): self.phone = False

    async def run():
        monkeypatch.setattr("service.identity.is_sandbox", lambda: False)
        fake = Fake()
        await local_port.bind(fake)
        assert fake.port is None
        said = await local_port.set_wanted("phone", True)
        assert not said["listening"] and fake.port is None and fake.phone   # a phone has its own socket
        await local_port.set_wanted("developer", True)
        await local_port.set_wanted("phone", False)
        assert fake.port == 8765 and not fake.phone
        assert local_port.wanted() == {"developer": True, "phone": False}
        again = Fake()
        await local_port.bind(again)
        assert again.port == 8765                       # kept across a restart
        (tmp_path / "port.json").write_text("{broken")
        await local_port.bind(again)
        assert again.port is None
        again.taken = True
        assert "Another program" in (await local_port.set_wanted("developer", True))["problem"]
        monkeypatch.setattr("service.identity.is_sandbox", lambda: True)
        monkeypatch.setenv("HARBOR_LOCAL_PORT", "8765")
        assert local_port.port_number() is None         # another data folder never takes the real port
        with pytest.raises(ValueError):
            await local_port.set_wanted("anything", True)
        await local_port.bind(None)

    asyncio.run(run())


# -- the card's end ----------------------------------------------------------------------------

def test_the_service_ends_when_the_card_is_killed(folder):
    """A card that is killed outright: started in its own process, which is then killed."""
    script = textwrap.dedent(f"""
        import sys, time
        sys.path[:0] = [{str(ROOT)!r}, {str(ROOT / 'tests')!r}]
        import test_linux_transport as t
        from pathlib import Path
        made = t.Service(Path({str(folder)!r})).ready()
        print(made.child.pid, flush=True)
        time.sleep(60)
    """)
    card = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True, cwd=ROOT)
    try:
        pid = int(card.stdout.readline())
        card.kill()
        card.wait()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.1)
        os.kill(pid, signal.SIGKILL)
        raise AssertionError("the service outlived its card")
    finally:
        card.stdout.close()
        if card.poll() is None:
            card.kill()
            card.wait()


def test_the_watch_follows_the_process_in_the_frame(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    env = {"HARBOR_LAUNCH_NONCE": "x"}
    monkeypatch.setattr(credential_pipe, "_shell", None)
    assert parent_watch.decide(env, 50) == parent_watch.OFF
    monkeypatch.setattr(credential_pipe, "_shell", peers.ShellIdentity(50, 1, BOOT))
    assert parent_watch.decide(env, 50) == parent_watch.WATCH
    for other in (1, 51):           # an orphan can be handed to a process other than pid 1
        assert parent_watch.decide(env, other) == parent_watch.GONE
    assert parent_watch.decide({}, 50) == parent_watch.OFF


# -- identity ----------------------------------------------------------------------------------

class _Request:
    def __init__(self, mark=None, headers=None):
        self.scope = {} if mark is None else {peers.SCOPE_KEY: mark}
        self.headers = headers or {}


def test_a_request_proves_nothing_once_the_card_is_gone(monkeypatch):
    from service.harbor_reset import caller_is_shell
    monkeypatch.setattr(os, "getppid", lambda: ME.pid)
    monkeypatch.setattr(peers, "start_ticks", lambda pid, proc=None: 4242)
    monkeypatch.setattr(peers, "boot_id", lambda proc=None: BOOT)
    assert peers.is_shell(_Request(ME)) and caller_is_shell(_Request(ME))
    assert not caller_is_shell(_Request(ME, {"x-forwarded-for": "127.0.0.1"}))
    for mark in (None, True, "shell", {"pid": ME.pid}):
        assert not peers.is_shell(_Request(mark))
    monkeypatch.setattr(peers, "start_ticks", lambda pid, proc=None: 4243)
    assert not peers.is_shell(_Request(ME))
    monkeypatch.setattr(peers, "start_ticks", lambda pid, proc=None: 4242)
    monkeypatch.setattr(os, "getppid", lambda: 1)
    assert not peers.is_shell(_Request(ME))


def test_app_only_checks_refuse_everything_but_the_card(monkeypatch):
    from fastapi import HTTPException
    from service import harbor_reset, main
    from service.proactive import api as proactive_api
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    # The Mac's proof must not be what lets a Linux caller in.
    monkeypatch.setattr(harbor_reset, "caller_is_parent_app", lambda *a, **k: True)
    looks_local = _Request(headers={"content-type": "application/json"})
    looks_local.scope.update(client=("127.0.0.1", 5), server=("127.0.0.1", 8765))
    checks = (lambda r: main._require_harbor_app(r, "no"), proactive_api._require_app, harbor_reset.require_app_caller)
    for check in checks:
        with pytest.raises(HTTPException) as refused:
            check(looks_local)
        assert refused.value.status_code == 403
    monkeypatch.setattr(peers, "is_parent", lambda shell: shell == ME)
    for check in checks:
        check(_Request(ME, {"content-type": "application/json"}))


@pytest.mark.parametrize("change", [
    {"shell_pid": 1}, {"shell_pid": True}, {"shell_pid": "7"}, {"shell_start": 0}, {"shell_start": -1},
    {"shell_boot": "x"}, {"shell_boot": None}, {"shell_boot": BOOT.upper().replace("0", "A")}])
def test_a_malformed_identity_is_refused(change):
    good = {"shell_pid": 7, "shell_start": 9, "shell_boot": BOOT}
    assert peers.identity_from(good) == peers.ShellIdentity(7, 9, BOOT)
    with pytest.raises(ValueError):
        peers.identity_from({**good, **change})


def _consume(monkeypatch, *, linux: bool, edit=lambda doc: None):
    """The real frame reader, in a child, on a frame the launcher wrote and `edit` changed."""
    script = textwrap.dedent(f"""
        import os, sys
        sys.path.insert(0, {str(ROOT)!r})
        from service import credential_pipe, hostplatform
        hostplatform.IS_LINUX = {linux}
        try:
            credential_pipe.consume("primary")
            print(credential_pipe.shell_identity(), credential_pipe.app_key_state()[0])
        except ValueError as error:
            print("refused")
    """)
    read_end, write_end = os.pipe()
    info = os.fstat(read_end)
    child = subprocess.Popen([sys.executable, "-c", script], stdin=read_end, stdout=subprocess.PIPE, text=True,
                             env={"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/"),
                                  "HARBOR_CREDENTIAL_PIPE": f"v1:{info.st_dev}:{info.st_ino}"})
    os.close(read_end)
    frame = launcher.credential_frame(pid=child.pid, app_key="e" * 64, generation="absent", shell=(7, 9, BOOT))
    doc = json.loads(frame[12:])
    edit(doc)
    body = json.dumps(doc).encode()
    os.write(write_end, frame[:8] + len(body).to_bytes(4, "big") + body)
    os.close(write_end)
    return child.communicate(timeout=60)[0].strip()


def test_version_two_frames_are_whole_and_linux_only(monkeypatch):
    try:
        assert _consume(monkeypatch, linux=True) == f"ShellIdentity(pid=7, start=9, boot='{BOOT}') True"
    except PermissionError:
        pytest.skip("needs child processes (refused by this sandbox)")
    assert _consume(monkeypatch, linux=False) == "refused"
    for edit in (lambda d: d.pop("app_key"), lambda d: d.pop("shell_start"), lambda d: d.update(extra=1),
                 lambda d: d.update(version=3), lambda d: d.update(version=1), lambda d: d.update(shell_pid=1)):
        assert _consume(monkeypatch, linux=True, edit=edit) == "refused"

    def as_version_one(doc):
        for name in ("shell_pid", "shell_start", "shell_boot"):
            del doc[name]
        doc["version"] = 1
    assert _consume(monkeypatch, linux=True, edit=as_version_one) == "None True"


@pytest.mark.skipif(not LINUX, reason="Linux only: the kernel's own records")
def test_the_kernels_records_agree_with_the_launcher():
    assert launcher.own_identity() == (os.getpid(), peers.start_ticks(os.getpid()), peers.boot_id())
    left, right = socket.socketpair(socket.AF_UNIX)
    with left, right:
        assert peers.peer_credentials(left) == (os.getpid(), os.getuid())
    with socket.socket() as tcp, pytest.raises(OSError):
        peers.peer_credentials(tcp)
