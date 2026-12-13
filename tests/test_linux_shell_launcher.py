"""The Linux launcher against a tiny fake engine and a fake service.

The fake service reads its stdin with the real service.credential_pipe.consume, so the
frame the launcher writes is checked by the same code the real service runs.
"""
from __future__ import annotations

import errno
import fcntl
import json
import os
import re
import signal
import socket
import socketserver
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "linux"))
from harbor_shell import client, launcher, paths  # noqa: E402
from harbor_shell.launcher import LaunchError, Launcher, Settings  # noqa: E402


class QuickServer(ThreadingHTTPServer):
    """ThreadingHTTPServer without HTTPServer.server_bind's reverse lookup of its own
    address (socket.getfqdn), which can take many seconds on a hosted Mac."""

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def _loopback_refusal(spawn: bool = True) -> str | None:
    """Why this process cannot run a real loopback listener (and, with `spawn`, a child
    process), or None. The macOS Simulation QA sandbox denies both; the tests below skip
    there, as tests/test_bundled_engine.py does, and run for real everywhere else."""
    try:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
    except OSError:
        return "needs loopback sockets (refused by this sandbox)"
    if spawn:
        try:
            subprocess.run([sys.executable, "-c", "pass"], check=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return "needs child processes (refused by this sandbox)"
    return None


def test_loopback_probe_reports_a_refused_bind(monkeypatch):
    def refuse(self, address):
        raise PermissionError("denied")
    monkeypatch.setattr(socket.socket, "bind", refuse)
    assert "loopback" in _loopback_refusal()


FAKE_ENGINE = r'''
import json, os, signal, stat, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
record, argv = sys.argv[1], sys.argv[2:]
with open(os.path.join(record, "pids"), "a") as out:
    out.write(f"{os.getpid()}\n")
port = int(argv[argv.index("--port") + 1])
key_file = argv[argv.index("--api-key-file") + 1]
info = os.stat(key_file)
mask = os.umask(0)
os.umask(mask)
with open(os.path.join(record, "engine.json"), "w") as out:
    json.dump({"argv": argv, "env": dict(os.environ), "key_mode": stat.S_IMODE(info.st_mode),
               "key": open(key_file).read(), "umask": mask}, out)
calls = [0]
class Health(BaseHTTPRequestHandler):
    def do_GET(self):
        calls[0] += 1
        # Loading first, as llama-server answers while it reads the model.
        self.send_response(503 if calls[0] < 3 else 200)
        self.end_headers()
        self.wfile.write(b'{"status":"ok"}')
    def log_message(self, *a):
        pass
import socketserver
class QuickServer(ThreadingHTTPServer):
    # No reverse lookup of the server's own address: slow on some hosted Macs.
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]
server = QuickServer(("127.0.0.1", port), Health)
def stop(*_):
    with open(os.path.join(record, "events"), "a") as out:
        out.write("engine-stopped\n")
    os._exit(0)
signal.signal(signal.SIGTERM, stop)
print("fake engine listening", flush=True)
server.serve_forever()
'''

FAKE_SERVICE = r'''
import http.client, json, os, signal, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
record, fd, locks, mode = sys.argv[1], int(sys.argv[2]), [int(n) for n in sys.argv[3:5]], sys.argv[5]
with open(os.path.join(record, "pids"), "a") as out:
    out.write(f"{os.getpid()}\n")
if mode == "fail":
    print("boom: invented start-up failure", file=sys.stderr, flush=True)
    sys.exit(3)
sys.path.insert(0, os.getcwd())
from service import credential_pipe, hostplatform
hostplatform.IS_LINUX = True            # the version 2 frame is read on Linux only
values, generation = credential_pipe.consume("primary")
required, key = credential_pipe.app_key_state()
engine_status = None
if "HARBOR_ENGINE_URL" in os.environ:
    engine = os.environ["HARBOR_ENGINE_URL"].rsplit(":", 1)[1]
    conn = http.client.HTTPConnection("127.0.0.1", int(engine), timeout=5)
    conn.request("GET", "/health")
    engine_status = conn.getresponse().status
mask = os.umask(0)
os.umask(mask)
with open(os.path.join(record, "service.json"), "w") as out:
    json.dump({"values": values, "generation": generation, "required": required, "key": key,
               "env": dict(os.environ), "cwd": os.getcwd(), "engine_status": engine_status,
               "umask": mask, "shell": vars(credential_pipe.shell_identity()), "parent": os.getppid(),
               "locks": [os.fstat(n).st_ino for n in locks]}, out)
class Api(BaseHTTPRequestHandler):
    def do_GET(self):
        body = {"service": "harbor-backend", "pid": os.getpid(),
                "launch_nonce": os.environ["HARBOR_LAUNCH_NONCE"] if mode != "stranger" else "invented"} if self.path == "/identity" else {"status": "ok"}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())
    def log_message(self, *a):
        pass
import socket, socketserver
class UnixServer(ThreadingHTTPServer):
    def __init__(self, listener):
        socketserver.BaseServer.__init__(self, ("", 0), Api)
        self.socket = listener
    def get_request(self):
        return self.socket.accept()[0], ("card", 0)
server = UnixServer(socket.socket(fileno=fd))
def stop(*_):
    with open(os.path.join(record, "events"), "a") as out:
        out.write("service-stopped\n")
    os._exit(0)
signal.signal(signal.SIGTERM, stop)
server.serve_forever()
'''


# The vault helper (service/linux/vault.py) as the launcher sees it: JSON lines, the answer
# last. record/vault-plan.json says what each call answers, by its arguments without --prompt;
# every call is written to record/events and record/vault-calls.
FAKE_VAULT = r'''
import json, os, sys, time
record, args = sys.argv[1], sys.argv[2:]
with open(os.path.join(record, "pids"), "a") as out:
    out.write(f"{os.getpid()} vault\n")
key = " ".join(a for a in args if a != "--prompt")
try:
    plan = json.load(open(os.path.join(record, "vault-plan.json")))
except FileNotFoundError:
    plan = {}
step = plan.get(key) or plan.get(args[0]) or {"lines": [{"ok": True, "state": "off", "open": False}]}
logs = os.environ.get("FAKE_VAULT_WATCH", "")
with open(os.path.join(record, "vault-calls"), "a") as out:
    out.write(json.dumps({"args": args, "own_session": os.getsid(0) == os.getpid(),
                          "watched_exists": bool(logs) and os.path.exists(logs),
                          "env_step": os.environ.get("HARBOR_VAULT_STEP")}) + "\n")
with open(os.path.join(record, "events"), "a") as out:
    out.write("vault-" + args[0] + "\n")
for line in step.get("lines", []):
    time.sleep(step.get("pause", 0))
    print(json.dumps(line), flush=True)
time.sleep(step.get("after", 0))
with open(os.path.join(record, "events"), "a") as out:
    out.write("vault-" + args[0] + "-done\n")
sys.exit(step.get("exit", 0))
'''

SHELL_START, SHELL_BOOT = 4242, "00000000-1111-2222-3333-444444444444"


@pytest.fixture
def runtime():
    """A short path: a Unix socket's name must fit in about 100 bytes, and pytest's own
    folders on a Mac do not."""
    with tempfile.TemporaryDirectory(prefix="hb-", dir="/tmp" if os.access("/tmp", os.W_OK) else None) as folder:
        yield paths.private_dir(Path(folder).resolve() / "run")


def _mac_peer_of(sock) -> tuple[int, int]:
    return struct.unpack("=i", sock.getsockopt(0, 2, 4))[0], os.getuid()        # LOCAL_PEERPID


@pytest.fixture
def setup(tmp_path, runtime, monkeypatch):
    reason = _loopback_refusal()
    if reason:
        pytest.skip(reason)
    if not sys.platform.startswith("linux"):        # no /proc to read it from
        monkeypatch.setattr(launcher, "own_identity", lambda: (os.getpid(), SHELL_START, SHELL_BOOT))
        monkeypatch.setattr(client, "peer_of", _mac_peer_of)
    record = tmp_path / "record"
    record.mkdir()
    (tmp_path / "fake_engine.py").write_text(FAKE_ENGINE)
    (tmp_path / "fake_service.py").write_text(FAKE_SERVICE)
    (tmp_path / "fake_vault.py").write_text(FAKE_VAULT)
    server = tmp_path / "engine" / "llama-server"
    server.parent.mkdir()
    server.write_text("not run: the fake engine stands in\n")
    model = tmp_path / "models" / "model.gguf"
    model.parent.mkdir()
    model.write_bytes(b"GGUF")
    (tmp_path / "home").mkdir()
    environ = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path / "home"),
        "HARBOR_HOME": str(tmp_path / "data"),
        "HARBOR_KEYCHAIN_LEGACY": "off",
        # Inherited values the launcher must not pass on.
        "LLAMA_ARG_HOST": "0.0.0.0",
        "LLAMA_API_KEY": "invented",
        "PYTHONPATH": str(tmp_path / "elsewhere"),
        "HARBOR_LAUNCH_NONCE": "invented-nonce",
        "HARBOR_LOCAL_OMLX_KEY": "b" * 64,
        "HARBOR_ENGINE_URL": "http://127.0.0.1:1",
    }

    def make(service_mode: str = "ok", **overrides) -> Settings:
        def engine_command(server_path, model_path, **kw):
            return [sys.executable, str(tmp_path / "fake_engine.py"), str(record),
                    *launcher.engine_command(server_path, model_path, **kw)]

        def service_command(python, socket_fd, *locks):
            return [str(python), str(tmp_path / "fake_service.py"), str(record), str(socket_fd),
                    *map(str, locks), service_mode]

        def vault_command(python, *arguments):
            return [str(python), str(tmp_path / "fake_vault.py"), str(record), *arguments]

        values = dict(
            engine_server=server, model=model, model_id="invented-model-id", context=16384,
            python=Path(sys.executable), backend_root=ROOT, site_packages=None,
            runtime=runtime, logs=paths.private_dir(tmp_path / "logs"),
            environ=environ, threads=2, engine_timeout=60, service_timeout=60,
            engine_command=engine_command, service_command=service_command, vault_command=vault_command)
        values.update(overrides)
        return Settings(**values)

    # Every launcher a test starts is stopped afterwards, even when the test failed or start()
    # didn't raise as it should; then anything still running from this test's folder is ended.
    # On a Mac nothing ends a child with its parent (PDEATHSIG is Linux's), and the stand-ins
    # run in sessions of their own.
    started: list[Launcher] = []
    real_start = Launcher.start

    def start(self):
        started.append(self)
        return real_start(self)
    monkeypatch.setattr(Launcher, "start", start)
    yield make, record, tmp_path
    for running in started:
        running.stop()
    survivors = _reap(record)
    # The vault helper may be left to finish a move by design; an engine or a service never.
    assert not [kind for kind in survivors.values() if kind != "vault"], survivors


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:         # someone else's now: the pid was used again
        return False
    try:
        finished, _ = os.waitpid(pid, os.WNOHANG)       # a child of this test process, not reaped yet
        return finished == 0
    except ChildProcessError:
        return True


def _reap(record: Path) -> dict[int, str]:
    """End every stand-in that wrote its pid to record/pids and still runs: {pid: kind}. Each runs
    in a session of its own (the launcher starts them so), which is ended with it."""
    try:
        lines = (record / "pids").read_text().split("\n")
    except FileNotFoundError:
        return {}
    running = {}
    for line in filter(None, lines):
        pid, *kind = line.split()
        if _alive(int(pid)):
            running[int(pid)] = kind[0] if kind else "child"
    for pid in running:
        try:
            if os.getpgid(pid) == pid and pid != os.getpgid(0):
                os.killpg(pid, signal.SIGKILL)
            else:
                os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + 10
    while any(_alive(pid) for pid in running) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not [pid for pid in running if _alive(pid)]
    return running


def test_the_reaper_ends_what_a_test_left_running(tmp_path):
    script = "import os, sys, time\nopen(sys.argv[1], 'a').write(f'{os.getpid()}\\n')\ntime.sleep(60)\n"
    left = subprocess.Popen([sys.executable, "-c", script, str(tmp_path / "pids")], start_new_session=True)
    try:
        deadline = time.monotonic() + 10
        while not (tmp_path / "pids").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _reap(tmp_path) == {left.pid: "child"}
        assert left.wait(10) is not None and not _alive(left.pid)
    finally:
        if left.poll() is None:
            left.kill()


def _json(path: Path) -> dict:
    return json.loads(path.read_text())


def test_start_hands_over_keys_and_environment_then_stops_in_order(setup):
    make, record, tmp = setup
    with Launcher(make()) as running:
        runtime = running.s.runtime
        assert isinstance(running.service_address, client.ServiceAddress)
        address = running.service_address.path
        assert address == runtime / "backend.sock" and stat.S_IMODE(address.stat().st_mode) == 0o600
        assert stat.S_IMODE(runtime.stat().st_mode) == 0o700
        key_file = runtime / "engine.key"
        assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
        engine = _json(record / "engine.json")
        service = _json(record / "service.json")
        engine_pid, service_pid = running.engine.pid, running.service.pid

    argv = engine["argv"]
    for flag, value in (("--host", "127.0.0.1"), ("--port", str(running.engine_port)),
                        ("--api-key-file", str(key_file)), ("--alias", "invented-model-id"),
                        ("--ctx-size", "16384"), ("--parallel", "1"), ("--threads", "2")):
        assert argv[argv.index(flag) + 1] == value
    assert "--no-webui" in argv and "--temp" not in argv
    assert engine["key_mode"] == 0o600 and len(engine["key"].strip()) == 64
    assert not any(name.startswith("LLAMA") for name in engine["env"])
    # macOS adds __CF_USER_TEXT_ENCODING to every process it starts.
    assert set(engine["env"]) - {"__CF_USER_TEXT_ENCODING"} <= {"PATH", "HOME", "LANG"}

    # The real consume() accepted the frame: the app key is required and is the launcher's.
    assert service["required"] is True and service["key"] == running.app_key
    assert service["values"] == {} and service["generation"] == "absent"
    env = service["env"]
    assert env["HARBOR_ENGINE_URL"] == f"http://127.0.0.1:{running.engine_port}"
    assert env["HARBOR_ENGINE_KEY_FILE"] == str(key_file)
    assert env["HARBOR_ENGINE_MODEL"] == "invented-model-id"
    assert env["HARBOR_ENGINE_CONTEXT"] == "16384"
    assert env["HARBOR_CREDENTIAL_GENERATION"] == "absent"
    assert (env["PYTHONUNBUFFERED"], env["PYTHONNOUSERSITE"], env["PYTHONDONTWRITEBYTECODE"]) == ("1", "1", "1")
    assert re.fullmatch("[0-9a-f]{32}", env["HARBOR_LAUNCH_NONCE"])      # this launch's, not the inherited one
    assert service["shell"]["pid"] == os.getpid() == service["parent"]
    for gone in ("PYTHONPATH", "HARBOR_LOCAL_OMLX_KEY", "HARBOR_CREDENTIAL_PIPE"):
        assert gone not in env
    assert env["HARBOR_HOME"] == str(tmp / "data")
    assert service["cwd"] == str(ROOT)
    assert service["engine_status"] == 200

    # Stopped: service first, then the engine; no key left behind.
    assert (record / "events").read_text().splitlines() == ["service-stopped", "engine-stopped"]
    assert not key_file.exists() and not address.exists()
    for pid in (engine_pid, service_pid):
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_service_that_fails_reports_its_log_and_stops_the_engine(setup):
    make, record, _ = setup
    running = Launcher(make(service_mode="fail"))
    with pytest.raises(LaunchError) as caught:
        running.start()
    assert "service" in str(caught.value)
    assert "boom: invented start-up failure" in caught.value.tail()
    assert running.engine.poll() is not None
    assert (record / "events").read_text().splitlines() == ["engine-stopped"]


class _SlowHealthy(BaseHTTPRequestHandler):
    def do_GET(self):
        time.sleep(1.0)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"status":"ok"}')

    def log_message(self, *a):
        pass


def test_dead_engine_with_a_healthy_port_is_refused(setup, monkeypatch):
    make, _, _ = setup
    stranger = QuickServer(("127.0.0.1", 0), _SlowHealthy)
    threading.Thread(target=stranger.serve_forever, daemon=True).start()
    try:
        monkeypatch.setattr(launcher, "free_port", lambda *a: stranger.server_address[1])
        settings = make(engine_command=lambda *a, **kw: [sys.executable, "-c", "import time; time.sleep(0.2)"])
        with pytest.raises(LaunchError, match="another program"):
            Launcher(settings).start()
    finally:
        stranger.shutdown()
        stranger.server_close()


def test_engine_that_exits_is_reported(setup):
    make, _, _ = setup
    settings = make(engine_command=lambda *a, **kw: [sys.executable, "-c",
                                                     "import sys; print('invented engine failure'); sys.exit(1)"])
    with pytest.raises(LaunchError, match="engine exited") as caught:
        Launcher(settings).start()
    assert "invented engine failure" in caught.value.tail()


def test_one_launcher_per_runtime_directory(setup):
    make, _, tmp = setup
    first = Launcher(make())
    first._take_runtime_lock()
    try:
        with pytest.raises(LaunchError, match="already running"):
            Launcher(make()).start()
    finally:
        first.stop()


def _others(make, folder: str) -> tuple[Path, Settings]:
    """The same person and data, started where XDG_RUNTIME_DIR is not set (cron, su)."""
    other = paths.private_dir(Path(folder).resolve() / "elsewhere")
    return other, make(runtime=other)


def test_one_harbor_per_data_folder_whatever_the_runtime_folder(setup):
    make, record, tmp = setup
    with tempfile.TemporaryDirectory(prefix="hb-", dir="/tmp") as folder:
        _, elsewhere = _others(make, folder)
        with Launcher(make()) as running:
            before = (record / "engine.json").stat().st_mtime_ns
            with pytest.raises(LaunchError) as caught:
                Launcher(elsewhere).start()
            # One plain sentence, and no second engine or service was started for it.
            assert str(caught.value) == (f"Harbor is already running with the same data ({tmp / 'data'}). "
                                         "Ask there, or quit it and try again.")
            assert (record / "engine.json").stat().st_mtime_ns == before
            # A link to the folder is the same folder.
            (tmp / "link").symlink_to(tmp / "data")
            elsewhere.environ = {**elsewhere.environ, "HARBOR_HOME": str(tmp / "link")}
            with pytest.raises(LaunchError, match="same data"):
                Launcher(elsewhere).start()
            assert client.get_json(running.service_address, "/health")[0] == 200
        Launcher(elsewhere)._take_data_lock()       # free again


def test_the_service_keeps_both_locks_after_its_launcher_is_gone(setup):
    make, record, _ = setup
    running = Launcher(make())
    running.start()
    try:
        held = _json(record / "service.json")["locks"]
        files = [running.s.runtime / "launcher.lock", paths.data_lock(running.s.environ)]
        assert held == [f.stat().st_ino for f in files]
        for attr in ("_lock_fd", "_data_lock_fd"):      # what a killed launcher leaves
            os.close(getattr(running, attr))
            setattr(running, attr, None)
        for file in files:
            with open(file) as mine, pytest.raises(BlockingIOError):
                fcntl.flock(mine, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        running.stop()
    for file in files:
        with open(file) as mine:
            fcntl.flock(mine, fcntl.LOCK_EX | fcntl.LOCK_NB)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_a_data_folder_on_a_disk_of_its_own_is_locked_inside_and_reset_keeps_that(tmp_path, monkeypatch):
    from service import harbor_reset, hostplatform
    from service.linux import data_lock
    disk = tmp_path / "disk"
    data = paths.private_dir(disk / "data")
    environ = {"HARBOR_HOME": str(data), "HOME": str(tmp_path)}
    disk.chmod(0o500)
    try:
        fd = launcher._open_data_lock(environ)
        assert os.path.samestat(os.fstat(fd), (data / launcher.INNER_LOCK).stat())
        fcntl.flock(fd, fcntl.LOCK_EX)
        assert data_lock.hold(data) is False
        os.close(fd)
    finally:
        disk.chmod(0o700)
    assert launcher.INNER_LOCK == data_lock.INNER_LOCK and data_lock.INNER_LOCK not in harbor_reset._keep()
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    assert data_lock.INNER_LOCK in harbor_reset._keep()


def test_a_disk_that_cannot_lock_is_named_with_what_to_do(setup, monkeypatch):
    make, _, tmp = setup

    def no_locks(_fd, _how):
        raise OSError(errno.ENOLCK, "No locks available")
    monkeypatch.setattr(launcher.fcntl, "flock", no_locks)
    with pytest.raises(LaunchError) as caught:
        Launcher(make()).start()
    assert str(caught.value) == (f"the disk that holds {tmp / 'data'} can't lock files, so Harbor can't keep its "
                                 "data safe there. Set HARBOR_HOME to a folder on this computer's own disk.")


def test_the_card_and_the_service_name_the_same_lock(tmp_path):
    from service.linux import data_lock
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    for name in ("real", "link", "absent"):
        home = tmp_path / name
        assert paths.data_lock({"HARBOR_HOME": str(home)}) == data_lock.lock_path(home)
        assert home.resolve() not in data_lock.lock_path(home).parents      # Reset empties the folder
    assert data_lock.lock_path(tmp_path / "link") == data_lock.lock_path(tmp_path / "real")


# -- who answers on the socket ---------------------------------------------------------------------

def test_nothing_is_sent_to_a_program_that_took_the_services_place(setup, monkeypatch):
    """Another program of this person puts its own socket where the service's was."""
    make, _, _ = setup
    with Launcher(make()) as running:
        address = running.service_address
        os.unlink(address.path)
        script = ("import socket, sys\ns = socket.socket(socket.AF_UNIX); s.bind(sys.argv[1]); s.listen()\n"
                  "print('up', flush=True)\n"
                  "while True:\n    c = s.accept()[0]; c.settimeout(10); print(len(c.recv(4096)), flush=True)")
        thief = subprocess.Popen([sys.executable, "-c", script, str(address.path)], stdout=subprocess.PIPE, text=True)
        try:
            assert thief.stdout.readline() == "up\n"
            state = client.Client(address, running.app_key).ask("an invented question")
            assert "another process answers" in state.status and not state.finished
            assert thief.stdout.readline() == "0\n"         # not the key, not the question
            with pytest.raises(LaunchError, match="another process answers"):
                running._service_ready(running.service.pid)
            assert thief.stdout.readline() == "0\n"
        finally:
            thief.kill()
            thief.wait()
            thief.stdout.close()


def test_an_answerer_that_cannot_be_told_is_refused(monkeypatch):
    class Alive:
        pid = 77
        def poll(self): return None
    address = client.ServiceAddress(Path("/nowhere"), Alive())
    for who, ok in (((77, os.getuid()), True), ((os.getpid(), os.getuid()), True),
                    ((78, os.getuid()), False), ((77, os.getuid() + 1), False), (None, False)):
        def peer_of(_sock, who=who):
            if who is None:
                raise OSError("no answer")
            return who
        monkeypatch.setattr(client, "peer_of", peer_of)
        if ok:
            address.check(None)
        else:
            with pytest.raises(client.NotHarborsService):
                address.check(None)
    monkeypatch.setattr(Alive, "poll", lambda self: 0)      # its pid may be someone else's by now
    monkeypatch.setattr(client, "peer_of", lambda _s: (77, os.getuid()))
    with pytest.raises(ConnectionError, match="has stopped"):
        address.check(None)


def test_the_card_is_closed_to_debuggers_before_it_has_a_key(setup, monkeypatch):
    make, _, _ = setup
    running = Launcher(make())

    def refuse():
        assert running.app_key is None and running._data_lock_fd is None
        raise LaunchError("cannot protect itself")
    monkeypatch.setattr(launcher, "close_to_debuggers", refuse)
    with pytest.raises(LaunchError, match="cannot protect"):
        running.start()


@pytest.mark.skipif(not sys.platform.startswith("linux") or os.geteuid() == 0,
                    reason="prctl and /proc are Linux, and root may read any process")
def test_another_program_cannot_read_the_cards_memory():
    script = ("import sys; sys.path.insert(0, sys.argv[1])\nfrom harbor_shell import launcher\n"
              "input(); launcher.close_to_debuggers(); print('closed', flush=True); input()")
    card = subprocess.Popen([sys.executable, "-c", script, str(ROOT / "linux")], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, text=True)
    look = [sys.executable, "-c", "import sys; open(f'/proc/{sys.argv[1]}/maps').read(1)", str(card.pid)]
    try:
        assert subprocess.run(look, capture_output=True).returncode == 0       # an ordinary program's can be
        card.stdin.write("\n")
        card.stdin.flush()
        assert card.stdout.readline() == "closed\n"
        assert b"PermissionError" in subprocess.run(look, capture_output=True).stderr
    finally:
        card.kill()
        card.communicate()


def test_missing_model_or_engine_is_a_clear_refusal(setup):
    make, _, tmp = setup
    with pytest.raises(LaunchError, match="harbor setup"):
        Launcher(make(model=tmp / "absent.gguf")).start()
    with pytest.raises(LaunchError, match="llama-server not found"):
        Launcher(make(engine_server=tmp / "absent")).start()


# -- pieces -------------------------------------------------------------------------------------

def test_write_secret_is_private_and_never_follows_or_replaces(tmp_path):
    path = tmp_path / "engine.key"
    launcher.write_secret(path, "c" * 64)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    with pytest.raises(FileExistsError):
        launcher.write_secret(path, "d" * 64)
    link = tmp_path / "link.key"
    link.symlink_to(tmp_path / "target")
    with pytest.raises(OSError):
        launcher.write_secret(link, "d" * 64)
    assert not (tmp_path / "target").exists()


def test_credential_generation(tmp_path):
    assert launcher.credential_generation(tmp_path) == "absent"
    moe = tmp_path / ".moe"
    moe.mkdir(mode=0o700)
    assert launcher.credential_generation(tmp_path) == "absent"
    marker = moe / ".credential-generation"
    marker.write_text("e" * 64)
    marker.chmod(0o600)
    assert launcher.credential_generation(tmp_path) == "e" * 64
    marker.chmod(0o644)
    with pytest.raises(LaunchError):
        launcher.credential_generation(tmp_path)
    marker.chmod(0o600)
    moe.chmod(0o770)
    with pytest.raises(LaunchError):
        launcher.credential_generation(tmp_path)


def test_credential_frame_shape():
    frame = launcher.credential_frame(pid=1234, app_key="f" * 64, generation="absent",
                                      shell=(99, SHELL_START, SHELL_BOOT))
    assert frame[:8] == b"HRBRCP1\n"
    body = frame[12:]
    assert int.from_bytes(frame[8:12], "big") == len(body)
    assert json.loads(body) == {"app_key": "f" * 64, "credentials": {}, "generation": "absent",
                                "pid": 1234, "role": "primary", "shell_boot": SHELL_BOOT, "shell_pid": 99,
                                "shell_start": SHELL_START, "uid": os.getuid(), "version": 2}


def test_physical_cores():
    two_sockets = "".join(f"processor : {n}\nphysical id : {n // 8}\ncore id : {(n % 8) // 2}\n\n"
                          for n in range(16))
    assert launcher.physical_cores(two_sockets) == 8          # 2 sockets x 4 cores, capped at 8
    small = "".join(f"processor : {n}\nphysical id : 0\ncore id : {n // 2}\n\n" for n in range(4))
    assert launcher.physical_cores(small) == 2
    assert 1 <= launcher.physical_cores("") <= launcher.MAX_THREADS


def test_listener_owner_from_a_fake_proc(tmp_path):
    proc = tmp_path / "proc"
    (proc / "net").mkdir(parents=True)
    header = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
    row = "   0: 0100007F:{port:04X} 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 {inode} 1\n"
    (proc / "net" / "tcp").write_text(header + row.format(port=40000, inode=777))
    fds = proc / "4242" / "fd"
    fds.mkdir(parents=True)
    (fds / "3").symlink_to("socket:[777]")
    (fds / "4").symlink_to("/dev/null")
    other = proc / "99" / "fd"
    other.mkdir(parents=True)
    (other / "3").symlink_to("socket:[888]")
    assert launcher.listener_pid_matches(4242, 40000, proc) is True
    assert launcher.listener_pid_matches(99, 40000, proc) is False
    assert launcher.listener_pid_matches(4242, 40001, proc) is False
    assert launcher.listener_pid_matches(4242, 40000, tmp_path / "no-proc") is None


def test_runtime_dir_prefers_a_private_xdg_dir(tmp_path):
    xdg = tmp_path / "xdg"
    xdg.mkdir(mode=0o700)
    env = {"HOME": str(tmp_path), "HARBOR_HOME": str(tmp_path / "data"), "XDG_RUNTIME_DIR": str(xdg)}
    path = paths.runtime_dir(env)
    assert path == xdg / "harbor" and stat.S_IMODE(path.stat().st_mode) == 0o700
    xdg.chmod(0o755)
    # Never inside the data folder: Reset Harbor empties that while the socket is in use.
    fallback = tmp_path / ".local" / "state" / "harbor" / "run"
    assert paths.runtime_dir(env) == fallback and stat.S_IMODE(fallback.stat().st_mode) == 0o700
    state = tmp_path / "state"
    assert paths.runtime_dir({**env, "XDG_STATE_HOME": str(state)}) == state / "harbor" / "run"
    assert paths.runtime_dir({**env, "XDG_STATE_HOME": "relative"}) == fallback


def test_data_root_choice(tmp_path):
    home = {"HOME": str(tmp_path)}
    assert paths.data_root(home) == tmp_path / ".moe"
    assert paths.is_real_data_root(home)
    assert paths.is_real_data_root({**home, "HARBOR_HOME": str(tmp_path / ".moe")})
    assert not paths.is_real_data_root({**home, "HARBOR_HOME": str(tmp_path / "other")})
    assert not paths.is_real_data_root({**home, "HARBOR_SANDBOX_HOME": "1"})
    assert paths.model_dir({**home, "HARBOR_MODEL_DIR": str(tmp_path / "cache")}) == tmp_path / "cache"
    assert paths.model_dir(home) == tmp_path / ".moe" / "engine" / "models"


def _engine_command(**extra):
    return launcher.engine_command(Path("/invented/llama-server"), Path("/invented/model.gguf"),
                                   port=5555, key_file=Path("/invented/engine.key"), model_id="m",
                                   context=4096, threads=2, **extra)


def test_engine_keeps_its_own_temperature_unless_one_is_set():
    assert "--temp" not in _engine_command() and "--temp" not in _engine_command(temperature=None)
    for environ in ({}, {"HARBOR_ENGINE_TEMPERATURE": ""}, {"HARBOR_ENGINE_TEMPERATURE": "  "}):
        assert launcher.engine_temperature(environ) is None


@pytest.mark.parametrize("raw,argument", [("0", "0"), ("0.0", "0"), ("-0", "0"), ("0.7", "0.7"),
                                          (" 2 ", "2"), ("1e-1", "0.1")])
def test_engine_temperature_reaches_the_engine_command(raw, argument):
    value = launcher.engine_temperature({"HARBOR_ENGINE_TEMPERATURE": raw})
    command = _engine_command(temperature=value)
    assert command[command.index("--temp") + 1] == argument
    assert command.count("--temp") == 1


@pytest.mark.parametrize("raw", ["-0.1", "2.1", "warm", "nan", "inf", "-inf", "0,5", "1 2", "--port"])
def test_a_temperature_that_is_not_0_to_2_is_refused_by_name(raw):
    with pytest.raises(LaunchError, match="HARBOR_ENGINE_TEMPERATURE must be a number from 0 to 2") as caught:
        launcher.engine_temperature({"HARBOR_ENGINE_TEMPERATURE": raw})
    assert repr(raw) in str(caught.value)


def test_settings_take_the_temperature_from_the_environment(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(launcher, "Settings", lambda **values: seen.update(values) or values)

    class _Lock:
        model_id, model_context = "m", 4096

    class _Layout:
        engine_server = python = backend_root = tmp_path
        site_packages = None

        def lock(self):
            return _Lock()

    monkeypatch.setattr(paths, "model_path", lambda lock, environ: tmp_path / "model.gguf")
    environ = {"HOME": str(tmp_path), "HARBOR_HOME": str(tmp_path / "data"),
               "XDG_RUNTIME_DIR": "", "HARBOR_ENGINE_TEMPERATURE": "0"}
    launcher.settings_from_layout(_Layout(), environ)
    assert seen["temperature"] == 0.0 and seen["service_umask"] is None
    launcher.settings_from_layout(_Layout(), environ, service_umask=0o002)
    assert seen["service_umask"] == 0o002
    launcher.settings_from_layout(_Layout(), {**environ, "HARBOR_ENGINE_TEMPERATURE": ""})
    assert seen["temperature"] is None
    with pytest.raises(LaunchError):
        launcher.settings_from_layout(_Layout(), {**environ, "HARBOR_ENGINE_TEMPERATURE": "hot"})


def test_start_passes_a_set_temperature_to_the_engine(setup):
    make, record, _ = setup
    with Launcher(make(temperature=0.0)):
        argv = _json(record / "engine.json")["argv"]
    assert argv[argv.index("--temp") + 1] == "0"


def test_service_gets_the_umask_harbor_was_started_with_and_the_engine_stays_private(setup):
    """`harbor` runs under 077 for its own files. A file the service saves for the user
    must get the permissions the user's other programs give, not come out owner-only."""
    make, record, _ = setup
    old = os.umask(0o077)                      # as the entry point leaves the launcher
    try:
        with Launcher(make(service_umask=0o002)):
            engine, service = _json(record / "engine.json"), _json(record / "service.json")
        assert os.umask(0o077) == 0o077        # the launcher's own mask was not touched
    finally:
        os.umask(old)
    assert service["umask"] == 0o002
    assert engine["umask"] == 0o077


def test_without_a_service_umask_the_service_keeps_the_launchers_and_the_engine_is_private(setup):
    make, record, _ = setup
    old = os.umask(0o027)
    try:
        with Launcher(make()):
            engine, service = _json(record / "engine.json"), _json(record / "service.json")
    finally:
        os.umask(old)
    assert service["umask"] == 0o027
    assert engine["umask"] == 0o077


def test_the_service_is_started_with_the_users_umask(setup, monkeypatch):
    make, _, _ = setup
    seen = []

    def spawn(self, command, **kw):
        seen.append(kw.get("umask"))
        if len(seen) == 2:                 # the engine came first; this is the service
            raise LaunchError("stop here")
        return original(self, command, **kw)

    original = Launcher._spawn
    monkeypatch.setattr(Launcher, "_spawn", spawn)
    with pytest.raises(LaunchError, match="stop here"):
        Launcher(make(service_umask=0o022)).start()
    assert seen == [0o077, 0o022]


def test_start_closes_a_data_folder_that_was_open_to_other_accounts(setup):
    """The service's files are only as private as the folder they are in, and one the
    user made beforehand is 0755 or 0775."""
    make, _, tmp = setup
    data = tmp / "data"
    data.mkdir()
    for mode in (0o755, 0o775):
        data.chmod(mode)
        with Launcher(make(service_umask=0o022)):
            assert stat.S_IMODE(data.stat().st_mode) == 0o700


def test_start_refuses_a_home_folder_others_can_write_and_does_not_repair_it(setup):
    make, record, tmp = setup
    settings = make()
    settings.environ = {name: value for name, value in settings.environ.items() if name != "HARBOR_HOME"}
    moe = tmp / "home" / ".moe"
    moe.mkdir()
    moe.chmod(0o775)
    with pytest.raises(LaunchError, match="only this user can write") as refused:
        Launcher(settings).start()
    assert str(refused.value).endswith(f"close it with: chmod 700 {moe}")
    assert stat.S_IMODE(moe.stat().st_mode) == 0o775
    assert not (record / "service.json").exists()
    moe.chmod(0o755)                           # readable by others, not writable: closed, then used
    with Launcher(settings):
        assert stat.S_IMODE(moe.stat().st_mode) == 0o700


def test_a_data_folder_that_cannot_be_closed_keeps_the_service_private(setup, monkeypatch):
    """Another user's folder, or a disk that keeps no permissions: the start goes on as
    it did before, with the service under the private umask, and says so."""
    make, record, tmp = setup
    monkeypatch.setattr(paths, "close_data_root", lambda environ: False)
    said = []
    old = os.umask(0o077)
    try:
        with Launcher(make(service_umask=0o022), say=said.append):
            service = _json(record / "service.json")
    finally:
        os.umask(old)
    assert service["umask"] == 0o077
    assert [line for line in said if "cannot be closed to other accounts" in line] == [
        f"{tmp / 'data'} cannot be closed to other accounts, so every file Harbor writes is "
        "readable by you alone, the ones it saves for you too."]
    said.clear()                               # started under 077 already: nothing to tell
    with Launcher(make(service_umask=0o077), say=said.append):
        assert _json(record / "service.json")["umask"] == 0o077
    assert not [line for line in said if "cannot be closed" in line]


def test_close_data_root(tmp_path, monkeypatch):
    env = {"HOME": str(tmp_path), "HARBOR_HOME": str(tmp_path / "new" / "data")}
    root = tmp_path / "new" / "data"

    def mode() -> int:
        return stat.S_IMODE(root.stat().st_mode)

    old = os.umask(0o022)
    try:
        assert paths.close_data_root(env) is True and mode() == 0o700     # missing: made, closed
        for before, after in ((0o755, 0o700), (0o775, 0o700), (0o777, 0o700), (0o750, 0o700),
                              (0o555, 0o500), (0o500, 0o500), (0o700, 0o700)):
            root.chmod(before)
            assert paths.close_data_root(env) is True, oct(before)
            assert mode() == after, oct(before)                           # the owner's bits are kept
        root.chmod(0o755)

        link = tmp_path / "link"                                          # a link to another disk, say
        link.symlink_to(root)
        assert paths.close_data_root({**env, "HARBOR_HOME": str(link)}) is True
        assert mode() == 0o700 and link.is_symlink()

        (tmp_path / "file").write_text("not a folder")
        assert paths.close_data_root({**env, "HARBOR_HOME": str(tmp_path / "file")}) is False
        (tmp_path / "dangling").symlink_to(tmp_path / "nowhere")
        assert paths.close_data_root({**env, "HARBOR_HOME": str(tmp_path / "dangling")}) is False
        assert not (tmp_path / "nowhere").exists()

        # A disk that refuses the change, and one that accepts it and keeps the old mode.
        root.chmod(0o755)
        real = os.fchmod
        monkeypatch.setattr(os, "fchmod", lambda fd, mode: (_ for _ in ()).throw(PermissionError("refused")))
        assert paths.close_data_root(env) is False and mode() == 0o755
        monkeypatch.setattr(os, "fchmod", lambda fd, mode: None)
        assert paths.close_data_root(env) is False and mode() == 0o755
        monkeypatch.setattr(os, "fchmod", real)

        owner = root.stat().st_uid
        monkeypatch.setattr(os, "getuid", lambda: owner + 1)
        assert paths.close_data_root(env) is False
        assert mode() == 0o755                                            # another user's: not touched
    finally:
        os.umask(old)


def _child_umask(hook) -> int:
    code = "import os; mask = os.umask(0); print(mask)"
    done = subprocess.run([sys.executable, "-c", code], preexec_fn=hook, capture_output=True,
                          text=True, timeout=60, check=True)
    return int(done.stdout)


def test_child_hook_sets_the_childs_umask_and_leaves_the_launchers():
    old = os.umask(0o077)
    try:
        assert _child_umask(launcher._child_hook(0o022)) == 0o022
        assert _child_umask(launcher._child_hook(0)) == 0          # 0 is a mask, not "unset"
        assert _child_umask(launcher._child_hook(None)) == 0o077   # None: the launcher's own
        assert os.umask(0o077) == 0o077
    finally:
        os.umask(old)
    if not sys.platform.startswith("linux"):
        assert launcher._child_hook(None) is None                  # nothing to do off Linux


def _service_env(environ):
    return launcher.service_environment(engine_port=5555, key_file=Path("/invented/engine.key"),
                                        model_id="m", context=4096, generation="absent",
                                        site_packages=None, launch_nonce="0" * 32, environ=environ)


def test_service_gets_the_same_absolute_data_root_as_the_launcher(tmp_path, monkeypatch):
    # The service starts in the backend folder, so a relative HARBOR_HOME must not reach it.
    monkeypatch.chdir(tmp_path)
    home = {"HOME": str(tmp_path / "home")}
    relative = {**home, "HARBOR_HOME": "harbor-test"}
    env = _service_env(relative)
    assert Path(env["HARBOR_HOME"]).is_absolute()
    assert env["HARBOR_HOME"] == str(paths.data_root(relative)) == str(tmp_path / "harbor-test")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    tilde = {**home, "HARBOR_HOME": "~/x"}
    assert _service_env(tilde)["HARBOR_HOME"] == str(paths.data_root(tilde)) == str(tmp_path / "home" / "x")
    assert "HARBOR_HOME" not in _service_env(home)
    assert _service_env({**home, "HARBOR_HOME": ""}).get("HARBOR_HOME", "") == ""


def test_free_port_skips_reserved_ports():
    reason = _loopback_refusal()
    if reason:
        pytest.skip(reason)
    assert launcher.free_port() not in launcher.RESERVED_PORTS


def test_source_checkout_layout():
    layout = paths.layout({"HARBOR_ENGINE_DIR": "/opt/invented/llama"})
    assert not layout.packaged
    assert layout.backend_root == ROOT
    assert layout.engine_server == Path("/opt/invented/llama/llama-server")
    assert layout.lock().model_id == "gemma-4-E2B-it-qat-q4_0"


def test_whoever_answers_must_be_our_child_in_this_launch(tmp_path, monkeypatch):
    launcher_obj = Launcher.__new__(Launcher)
    launcher_obj.service_address, launcher_obj._launch_nonce = tmp_path / "backend.sock", "a" * 32
    monkeypatch.setattr(Launcher, "service_log", tmp_path / "service.log")
    for pid, nonce, ok in ((77, "a" * 32, True), (78, "a" * 32, False), (77, "b" * 32, False), (77, None, False)):
        body = {"service": "harbor-backend", "pid": pid, "launch_nonce": nonce}
        monkeypatch.setattr(launcher, "get_json", lambda *a, body=body, **kw: (200, body))
        if ok:
            assert launcher_obj._service_ready(77) is True
        else:
            with pytest.raises(LaunchError, match="another process"):
                launcher_obj._service_ready(77)


def test_a_service_from_another_launch_is_refused(setup):
    make, _, _ = setup
    with pytest.raises(LaunchError, match="another process"):
        Launcher(make(service_mode="stranger")).start()


def test_own_identity_is_read_from_proc(tmp_path):
    here = tmp_path / str(os.getpid())
    here.mkdir()
    fields = ["S"] + ["0"] * 18 + ["987654"] + ["0"] * 10
    (here / "stat").write_text(f"{os.getpid()} (a ) b) " + " ".join(fields))
    (tmp_path / "sys/kernel/random").mkdir(parents=True)
    (tmp_path / "sys/kernel/random/boot_id").write_text(SHELL_BOOT + "\n")
    assert launcher.own_identity(tmp_path) == (os.getpid(), 987654, SHELL_BOOT)
    with pytest.raises(LaunchError, match="/proc"):
        launcher.own_identity(tmp_path / "absent")


def test_socket_replaces_a_stale_one_and_a_long_path_is_a_clear_refusal(runtime, tmp_path):
    reason = _loopback_refusal()
    if reason:
        pytest.skip(reason)
    (runtime / "backend.sock").write_text("left behind")
    sock, path = launcher.listening_socket(runtime)
    with sock:
        assert stat.S_ISSOCK(path.stat().st_mode) and stat.S_IMODE(path.stat().st_mode) == 0o600
    long = runtime / ("x" * 120)
    long.mkdir()
    with pytest.raises(LaunchError, match="cannot open Harbor's socket"):
        launcher.listening_socket(long)


def test_a_new_launcher_waits_for_the_service_an_earlier_one_left(setup, monkeypatch):
    make, _, _ = setup
    settings = make()
    # The orphan holds the lock the way the service does: an inherited descriptor.
    first = Launcher(settings)
    first._take_runtime_lock()
    orphan = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1.5)"], pass_fds=(first._lock_fd,))
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    os.pwrite(first._lock_fd, str(gone.pid).encode().ljust(12), 0)        # its launcher is gone
    os.close(first._lock_fd)
    first._lock_fd = None
    second = Launcher(settings)
    began = time.monotonic()
    second._take_runtime_lock()
    assert time.monotonic() - began > 0.5 and orphan.wait(10) == 0
    second.stop()


def test_finishing_a_reset_removes_the_marker_once_and_reports_leftovers(tmp_path):
    marker = tmp_path / ".reset-pending"
    assert launcher.finish_reset(tmp_path) is None
    marker.write_text(json.dumps({"phase": "first-pass", "problems": []}))
    assert launcher.finish_reset(tmp_path) is None and marker.exists()      # the service is not done
    marker.write_text(json.dumps({"phase": "erased", "problems": ["One file stayed.", 7]}))
    (tmp_path / ".reset-pending.app").write_text("x")
    assert launcher.finish_reset(tmp_path) == ["One file stayed."]
    assert not marker.exists() and not (tmp_path / ".reset-pending.app").exists()
    other = tmp_path / "elsewhere"
    other.write_text(json.dumps({"phase": "erased"}))
    marker.symlink_to(other)
    assert launcher.finish_reset(tmp_path) is None and other.exists()


def test_exited_names_the_child_that_stopped_with_its_code_and_log(tmp_path, monkeypatch):
    (tmp_path / "service.log").write_text("first\nthe last invented line\n")
    monkeypatch.setattr(Launcher, "service_log", tmp_path / "service.log")
    monkeypatch.setattr(Launcher, "engine_log", tmp_path / "engine.log")
    launcher_obj = Launcher.__new__(Launcher)
    launcher_obj.service = launcher_obj.engine = None
    assert launcher_obj.exited() is None                   # nothing started yet
    engine = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    service = subprocess.Popen([sys.executable, "-c", "raise SystemExit(7)"])
    try:
        launcher_obj.engine, launcher_obj.service = engine, service
        service.wait(10)
        error = launcher_obj.exited()
        assert str(error) == "Harbor's service stopped (exit code 7)"
        assert error.tail().endswith("the last invented line\n")
        launcher_obj.service = None
        assert launcher_obj.exited(wait=0.2) is None       # the engine still runs
        engine.kill()
        engine.wait(10)
        assert str(launcher_obj.exited()) == ("Harbor's engine stopped "
                                              "(killed by signal SIGKILL, possibly out of memory)")
    finally:
        for child in (engine, service):
            if child.poll() is None:
                child.kill()
                child.wait()


def test_exit_status_names_the_signal_rather_than_a_negative_code():
    assert launcher._how(0) == "exit code 0"
    assert launcher._how(137) == "exit code 137"
    assert launcher._how(-signal.SIGTERM) == "killed by signal SIGTERM"
    assert launcher._how(-signal.SIGKILL) == "killed by signal SIGKILL, possibly out of memory"
    assert launcher._how(-200) == "killed by signal 200"


def test_launcher_entry_makes_a_fresh_data_root_private_under_umask_002(tmp_path, monkeypatch):
    import signal
    from harbor_shell import cli
    monkeypatch.setattr(signal, "signal", lambda *a: None)
    old = os.umask(0o002)
    try:
        monkeypatch.setattr(cli.paths, "layout", lambda: (_ for _ in ()).throw(paths.PathError("stop")))
        assert cli.main(["version"]) == 4          # the entry point set the umask, then stopped
        root = tmp_path / "home" / ".moe"
        paths.private_dir(root / "run")
        paths.model_dir({"HARBOR_HOME": str(root)}).mkdir(parents=True)
    finally:
        os.umask(old)
    for path in (root, root / "run", root / "engine", root / "engine" / "models"):
        assert stat.S_IMODE(path.stat().st_mode) & 0o077 == 0, path


def test_verified_survives_an_unwritable_stamp(tmp_path):
    import hashlib
    from harbor_shell import fetch
    from harbor_shell.lock import Asset
    data = b"GGUF-model"
    model = tmp_path / "m.gguf"
    model.write_bytes(data)
    asset = Asset(name="m.gguf", url="https://example.invalid/m", size=len(data),
                  sha256=hashlib.sha256(data).hexdigest())
    (tmp_path / "m.gguf.verified").mkdir()          # the stamp cannot be written as a file
    assert fetch.verified(model, asset) is True


def test_main_reports_an_os_error_as_could_not_start(monkeypatch, capsys):
    import signal
    from harbor_shell import cli
    monkeypatch.setattr(signal, "signal", lambda *a: None)
    monkeypatch.setattr(cli.paths, "layout", lambda: object())
    monkeypatch.setattr(cli, "version", lambda layout: (_ for _ in ()).throw(OSError("disk full")))
    assert cli.main(["version"]) == 4
    assert "could not start" in capsys.readouterr().err


def test_gui_needs_gtk4_and_doctor_names_what_is_missing(monkeypatch, capsys):
    from harbor_shell import cli
    monkeypatch.setattr(cli, "_has_gtk4", lambda: False)
    assert cli.gui_available({"DISPLAY": ":0"}) is False
    monkeypatch.setattr(cli, "_has_gtk4", lambda: True)
    assert cli.gui_available({"DISPLAY": ":0"}) is True
    assert cli.gui_available({}) is False


def test_the_service_owns_the_engine_and_needs_no_model_to_start(setup):
    make, record, _ = setup
    settings = make(service_owns_engine=True)
    settings.model.unlink()
    with Launcher(settings) as running:
        assert running.engine is None and running.service.poll() is None
        assert not (record / "engine.json").exists()
        env = _json(record / "service.json")["env"]
    assert env["HARBOR_ENGINE_OWNER"] == "service"
    assert not [name for name in env if name.startswith("HARBOR_ENGINE_") and name != "HARBOR_ENGINE_OWNER"]


def test_the_service_owns_the_engine_unless_the_environment_says_otherwise(tmp_path, monkeypatch):
    monkeypatch.setenv("HARBOR_ENGINE_DIR", str(tmp_path))
    place = paths.layout()
    environ = {"HARBOR_HOME": str(tmp_path / "home"), "HOME": str(tmp_path)}
    assert launcher.settings_from_layout(place, environ).service_owns_engine
    assert not launcher.settings_from_layout(place, {**environ, "HARBOR_ENGINE_OWNER": "launcher"}).service_owns_engine


# -- the vault (docs/linux/vault.md) -----------------------------------------------------------

OPEN = {"ok": True, "state": "active", "open": True}


def _vault(setup, plan: dict | None = None, **overrides) -> tuple[Settings, Path, Path]:
    """Settings for the real data folder of an invented home, where the vault applies."""
    make, record, tmp = setup
    if plan is not None:
        (record / "vault-plan.json").write_text(json.dumps(plan))
    settings = make(**overrides)
    settings.environ = {name: value for name, value in settings.environ.items() if name != "HARBOR_HOME"}
    settings.logs = tmp / "home" / ".moe" / "logs"
    settings.environ["FAKE_VAULT_WATCH"] = str(settings.logs)
    return settings, record, tmp


def _calls(record: Path) -> list[dict]:
    path = record / "vault-calls"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def _events(record: Path) -> list[str]:
    path = record / "events"
    return path.read_text().split() if path.exists() else []


def test_the_vault_opens_before_harbor_touches_its_folder_and_closes_after_both_stop(setup):
    settings, record, tmp = _vault(setup, {"mount": {"lines": [OPEN]}, "unmount": {"lines": [OPEN]}})
    with Launcher(settings) as running:
        assert _json(record / "service.json")["env"]["HARBOR_VAULT_STEP"] == "1"
        assert settings.logs.is_dir()
        assert [call["args"] for call in _calls(record)] == [["mount", "--prompt"]]
    calls = _calls(record)
    assert [call["args"] for call in calls] == [["mount", "--prompt"], ["unmount"]]
    assert not calls[0]["watched_exists"]               # nothing in ~/.moe before the vault is open
    assert all(call["own_session"] for call in calls)   # a move is never cut off with Harbor
    events = _events(record)
    assert events.index("vault-unmount") > max(events.index("service-stopped"), events.index("engine-stopped"))
    assert running.service is not None


def test_another_data_folder_has_no_vault(setup):
    make, record, _ = setup
    with Launcher(make()):
        pass
    assert _calls(record) == []


def test_a_vault_that_is_off_or_was_not_opened_here_is_not_closed(setup):
    settings, record, _ = _vault(setup)                  # the default answer: off
    with Launcher(settings):
        pass
    assert [call["args"][0] for call in _calls(record)] == ["mount"]


@pytest.mark.parametrize("pending", ["on", "off"])
def test_a_waiting_change_asks_the_window_and_starts_nothing(setup, pending):
    settings, record, _ = _vault(setup, {"mount": {"lines": [{**OPEN, "pending": pending}]}})
    with pytest.raises(launcher.VaultQuestion) as asked:
        Launcher(settings).start()
    assert asked.value.vault_question == launcher.VAULT_QUESTIONS[pending]
    assert str(asked.value) == launcher.VAULT_QUESTIONS[pending]["title"]
    assert set(asked.value.vault_question) == {"pending", "title", "text", "yes", "no"}
    assert not (record / "service.json").exists() and not settings.logs.exists()
    assert [call["args"] for call in _calls(record)] == [["mount", "--prompt"], ["unmount"]]


def test_yes_carries_out_only_the_waiting_change_and_says_how_far_it_is(setup):
    moved = {"lines": [{"step": "copying", "done": 1, "total": 4}, {"step": "copying", "done": 4, "total": 4},
                       {"step": "saving", "done": 0, "total": 0}, OPEN]}
    settings, record, _ = _vault(setup, {"mount": {"lines": [{**OPEN, "state": "off", "open": False, "pending": "on"}]},
                                         "mount --progress --agreed-on": moved})
    heard = []
    with Launcher(settings, vault="yes", vault_pending="on", progress=lambda line, part: heard.append((line, part))):
        assert (record / "service.json").exists()
    assert [call["args"] for call in _calls(record)] == [
        ["mount", "--prompt"], ["mount", "--prompt", "--progress", "--agreed-on"], ["unmount"]]
    assert heard == [("Moving your data into the vault, 25%", 0.25), ("Moving your data into the vault, 100%", 1.0),
                     ("Moving your data into the vault, 0%", 0.0)]


def test_not_now_declines_and_starts_as_it_was(setup):
    settings, record, _ = _vault(setup, {"mount": {"lines": [{**OPEN, "pending": "off"}]}})
    with Launcher(settings, vault="no", vault_pending="off"):
        pass
    assert [call["args"] for call in _calls(record)] == [["mount", "--prompt"], ["decline"], ["unmount"]]


def test_a_terminal_leaves_it_waiting_and_says_where_to_answer(setup):
    settings, record, _ = _vault(setup, {"mount": {"lines": [{**OPEN, "pending": "on"}]}})
    said = []
    with Launcher(settings, vault="later", say=said.append):
        assert (record / "service.json").exists()
    assert launcher.VAULT_WAITING in said
    assert [call["args"] for call in _calls(record)] == [["mount", "--prompt"], ["unmount"]]


def test_a_closing_window_leaves_a_move_to_finish_by_itself(setup):
    class Closing(Exception):
        pass

    moved = {"lines": [{"step": "copying", "done": 1, "total": 2}, OPEN], "after": 1.5}
    settings, record, _ = _vault(setup, {"mount": {"lines": [{**OPEN, "pending": "off"}]},
                                         "mount --progress --agreed-off": moved})

    def progress(line, part):
        raise Closing

    with pytest.raises(Closing):
        Launcher(settings, vault="yes", vault_pending="off", progress=progress).start()
    assert not (record / "service.json").exists()
    deadline = time.monotonic() + 30
    while "vault-mount-done" not in _events(record)[2:] and time.monotonic() < deadline:
        time.sleep(0.1)
    assert _events(record).count("vault-mount-done") == 2          # the move ran to its end
    assert "vault-unmount" not in _events(record)


@pytest.mark.parametrize("answer, said", [
    ({"ok": False, "code": "busy", "message": "invented", "recovery": False}, launcher.VAULT_BUSY),
    ({"ok": False, "code": "key_unreadable", "message": "invented", "recovery": False, "needs": "keyring"},
     launcher.VAULT_LOCKED["keyring"]),
    ({"ok": False, "code": "key_unreadable", "message": "invented", "recovery": False, "needs": "passphrase"},
     launcher.VAULT_LOCKED["passphrase"]),
    ({"ok": False, "code": "key_lost", "message": "invented", "recovery": True}, launcher.VAULT_LOCKED["recovery"]),
    ({"ok": False, "code": "unavailable", "message": "Invented plain words.", "recovery": False}, "Invented plain words."),
    (None, launcher.VAULT_FAILED),
])
def test_a_vault_that_cannot_open_stops_the_start_in_plain_words(setup, answer, said):
    settings, record, _ = _vault(setup, {"mount": {"lines": [answer] if answer else [], "exit": 76}})
    with pytest.raises(LaunchError) as refused:
        Launcher(settings, vault="yes", vault_pending="on").start()
    assert str(refused.value) == said
    assert not (record / "service.json").exists() and not settings.logs.exists()
    assert [call["args"][0] for call in _calls(record)] == ["mount"]


def test_a_turn_on_that_needs_the_passphrase_is_not_tried(setup):
    settings, record, _ = _vault(setup, {"mount": {"lines": [{**OPEN, "state": "off", "open": False,
                                                              "pending": "on", "needs": "passphrase"}]}})
    with pytest.raises(LaunchError, match="passphrase"):
        Launcher(settings, vault="yes", vault_pending="on").start()
    assert [call["args"][0] for call in _calls(record)] == ["mount"]


def test_the_engine_reads_its_model_where_the_vault_keeps_models(setup):
    _, _, tmp = setup
    outside = tmp / "outside" / "models"
    outside.mkdir(parents=True)
    (outside / "model.gguf").write_bytes(b"GGUF")
    settings, record, _ = _vault(setup, {"mount": {"lines": [{**OPEN, "models": str(outside)}]}})
    with Launcher(settings):
        argv = _json(record / "engine.json")["argv"]
    assert argv[argv.index("--model") + 1] == str(outside / "model.gguf")


def test_settings_make_nothing_in_the_data_folder(tmp_path):
    class Place:
        engine_server, python, backend_root, site_packages = tmp_path / "s", Path(sys.executable), ROOT, None

        @staticmethod
        def lock():
            return paths.layout({}).lock()

    environ = {"HOME": str(tmp_path), "XDG_RUNTIME_DIR": "", "XDG_STATE_HOME": str(tmp_path / "state")}
    settings = launcher.settings_from_layout(Place(), environ)
    assert settings.logs == tmp_path / ".moe" / "logs" and not (tmp_path / ".moe").exists()


@pytest.mark.parametrize("how", [{"vault": "always"}, {"vault": "yes"}, {"vault": "no", "vault_pending": "maybe"},
                                 {"vault": "later", "vault_pending": "on"}, {"vault_pending": "on"}])
def test_only_the_windows_answers_are_taken_and_each_names_its_change(how):
    with pytest.raises(ValueError):
        Launcher(None, **how)


@pytest.mark.parametrize("answer", ["yes", "no"])
def test_an_answer_to_another_change_asks_again_and_does_nothing(setup, answer):
    settings, record, _ = _vault(setup, {"mount": {"lines": [{**OPEN, "pending": "off"}]}})
    with pytest.raises(launcher.VaultQuestion) as asked:
        Launcher(settings, vault=answer, vault_pending="on").start()
    assert asked.value.vault_question["pending"] == "off"
    assert [call["args"] for call in _calls(record)] == [["mount", "--prompt"], ["unmount"]]
    assert not (record / "service.json").exists()


@pytest.mark.parametrize("state", ["active", "migrating", "disabling"])
def test_a_vault_that_is_on_but_not_open_starts_nothing(setup, state):
    settings, record, _ = _vault(setup, {"mount": {"lines": [{"ok": True, "state": state, "open": False}]}})
    with pytest.raises(LaunchError) as refused:
        Launcher(settings).start()
    assert str(refused.value) == launcher.VAULT_FAILED
    assert not (record / "service.json").exists() and not settings.logs.exists()
    assert [call["args"][0] for call in _calls(record)] == ["mount"]          # not opened here: not closed


def test_the_vault_is_closed_while_the_locks_are_still_held(setup, monkeypatch):
    settings, record, _ = _vault(setup, {"mount": {"lines": [OPEN]}, "unmount": {"lines": [OPEN]}})
    held = []
    real = launcher.Launcher._run_vault

    def run(self, *arguments, **kw):
        if arguments[0] == "unmount":
            held.append((self._lock_fd, self._data_lock_fd))
        return real(self, *arguments, **kw)
    monkeypatch.setattr(launcher.Launcher, "_run_vault", run)
    with Launcher(settings):
        pass
    ((lock, data_lock),) = held
    assert lock is not None and data_lock is not None


def test_a_failure_after_the_vault_opened_closes_it_again(setup):
    settings, record, _ = _vault(setup, {"mount": {"lines": [OPEN]}, "unmount": {"lines": [OPEN]}}, service_mode="fail")
    with pytest.raises(LaunchError):
        Launcher(settings).start()
    assert [call["args"][0] for call in _calls(record)] == ["mount", "unmount"]
    events = _events(record)
    assert events.index("vault-unmount") > events.index("engine-stopped")


def test_a_stop_during_a_move_leaves_the_vault_alone_and_starts_nothing(setup):
    moved = {"lines": [{"step": "copying", "done": 1, "total": 2}, OPEN], "pause": 0.5}
    settings, record, _ = _vault(setup, {"mount": {"lines": [{**OPEN, "pending": "on"}]},
                                         "mount --progress --agreed-on": moved})
    running = Launcher(settings, vault="yes", vault_pending="on")
    stopper = []

    def progress(line, part):
        if not stopper:
            stopper.append(threading.Thread(target=running.stop))
            stopper[0].start()
            stopper[0].join()
    running._progress = progress
    with pytest.raises(LaunchError) as refused:
        running.start()
    assert str(refused.value) == launcher.STOPPED
    assert not (record / "service.json").exists() and not (record / "engine.json").exists()
    assert "vault-unmount" not in _events(record)


def test_a_launcher_run_engine_reads_and_fetches_its_model_only_once_the_vault_is_open(setup):
    settings, record, tmp = _vault(setup, {"mount": {"lines": [{**OPEN, "models": str(setup[2] / "vaulted")}]}})
    (tmp / "vaulted").mkdir()
    seen = []

    def prepare(dest):
        seen.append((dest, [call["args"] for call in _calls(record)]))
        dest.write_bytes(b"GGUF")
    with Launcher(settings, prepare_model=prepare):
        pass
    assert seen == [(tmp / "vaulted" / "model.gguf", [["mount", "--prompt"]])]


def test_a_stop_just_before_the_engine_starts_means_no_engine_starts(setup, monkeypatch):
    settings, record, _ = _vault(setup, {"mount": {"lines": [OPEN]}, "unmount": {"lines": [OPEN]}})
    running = Launcher(settings)
    made = paths.private_dir

    def logs_then_stopped(folder):              # the last step before the engine: a stop comes now
        made(folder)
        stopper = threading.Thread(target=running.stop)
        stopper.start()
        stopper.join()
        return folder
    monkeypatch.setattr(launcher.paths, "private_dir", logs_then_stopped)
    with pytest.raises(LaunchError) as refused:
        running.start()
    assert str(refused.value) == launcher.STOPPED
    assert not (record / "engine.json").exists() and not (record / "service.json").exists()
    assert running.engine is None and running.service is None
    assert [call["args"][0] for call in _calls(record)] == ["mount", "unmount"]     # closed once, by the stop


@pytest.mark.parametrize("answer", [{"ok": True, "open": False}, {"ok": True}])
def test_an_answer_with_no_state_is_not_taken_as_off(setup, answer):
    settings, record, _ = _vault(setup, {"mount": {"lines": [answer]}})
    with pytest.raises(LaunchError) as refused:
        Launcher(settings).start()
    assert str(refused.value) == launcher.VAULT_FAILED
    assert not (record / "service.json").exists()


def test_a_hung_unmount_does_not_hold_up_stop(setup, monkeypatch):
    monkeypatch.setattr(launcher, "UNMOUNT_TIMEOUT", 1.0)
    settings, record, _ = _vault(setup, {"mount": {"lines": [OPEN]}, "unmount": {"lines": [], "after": 20}})
    running = Launcher(settings)
    running.start()
    began = time.monotonic()
    running.stop()
    assert time.monotonic() - began < 10
    assert running._lock_fd is None and running._data_lock_fd is None
    assert "vault-unmount" in _events(record) and "vault-unmount-done" not in _events(record)


def test_no_download_starts_after_a_stop(setup, monkeypatch):
    settings, record, _ = _vault(setup, {"mount": {"lines": [OPEN]}, "unmount": {"lines": [OPEN]}})
    fetched = []
    running = Launcher(settings, prepare_model=fetched.append)
    real = launcher.Launcher._open_vault

    def opened_then_stopped(self):
        real(self)
        stopper = threading.Thread(target=self.stop)
        stopper.start()
        stopper.join()
    monkeypatch.setattr(launcher.Launcher, "_open_vault", opened_then_stopped)
    with pytest.raises(LaunchError, match="closed while it was starting"):
        running.start()
    assert fetched == []


def test_stop_is_not_held_up_while_the_engine_is_still_loading(setup):
    """Only the spawn runs under the stop lock, never the wait for the engine to be ready."""
    settings, record, tmp = _vault(setup, {"mount": {"lines": [OPEN]}, "unmount": {"lines": [OPEN]}})
    (tmp / "slow_engine.py").write_text(                                   # a model that takes long to load
        "import os, sys, time\nopen(os.path.join(sys.argv[1], 'pids'), 'a').write(f'{os.getpid()}\\n')\ntime.sleep(60)\n")
    settings.engine_command = lambda *a, **kw: [sys.executable, str(tmp / "slow_engine.py"), str(record)]
    settings.engine_timeout = 60
    running = Launcher(settings)
    failed = []

    def start():
        try:
            running.start()
        except LaunchError as error:
            failed.append(error)
    starter = threading.Thread(target=start)
    starter.start()
    deadline = time.monotonic() + 30
    while running.engine is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert running.engine is not None
    time.sleep(0.5)                             # well inside the wait for /health
    began = time.monotonic()
    running.stop()
    assert time.monotonic() - began < 5
    starter.join(15)
    assert not starter.is_alive() and failed
    assert running.engine.poll() is not None
    assert not (record / "service.json").exists()
