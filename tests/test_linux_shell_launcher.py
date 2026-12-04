"""The Linux launcher against a tiny fake engine and a fake service.

The fake service reads its stdin with the real service.credential_pipe.consume, so the
frame the launcher writes is checked by the same code the real service runs.
"""
from __future__ import annotations

import json
import os
import stat
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "linux"))
from harbor_shell import launcher, paths  # noqa: E402
from harbor_shell.launcher import LaunchError, Launcher, Settings  # noqa: E402

FAKE_ENGINE = r'''
import json, os, signal, stat, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
record, argv = sys.argv[1], sys.argv[2:]
port = int(argv[argv.index("--port") + 1])
key_file = argv[argv.index("--api-key-file") + 1]
info = os.stat(key_file)
with open(os.path.join(record, "engine.json"), "w") as out:
    json.dump({"argv": argv, "env": dict(os.environ), "key_mode": stat.S_IMODE(info.st_mode),
               "key": open(key_file).read()}, out)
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
server = ThreadingHTTPServer(("127.0.0.1", port), Health)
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
record, port, mode = sys.argv[1], int(sys.argv[2]), sys.argv[3]
if mode == "fail":
    print("boom: invented start-up failure", file=sys.stderr, flush=True)
    sys.exit(3)
sys.path.insert(0, os.getcwd())
from service import credential_pipe
values, generation = credential_pipe.consume("primary")
required, key = credential_pipe.app_key_state()
engine = os.environ["HARBOR_ENGINE_URL"].rsplit(":", 1)[1]
conn = http.client.HTTPConnection("127.0.0.1", int(engine), timeout=5)
conn.request("GET", "/health")
engine_status = conn.getresponse().status
with open(os.path.join(record, "service.json"), "w") as out:
    json.dump({"values": values, "generation": generation, "required": required, "key": key,
               "env": dict(os.environ), "cwd": os.getcwd(), "engine_status": engine_status}, out)
class Api(BaseHTTPRequestHandler):
    def do_GET(self):
        body = {"service": "harbor-backend", "pid": os.getpid()} if self.path == "/identity" else {"status": "ok"}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())
    def log_message(self, *a):
        pass
server = ThreadingHTTPServer(("127.0.0.1", port), Api)
def stop(*_):
    with open(os.path.join(record, "events"), "a") as out:
        out.write("service-stopped\n")
    os._exit(0)
signal.signal(signal.SIGTERM, stop)
server.serve_forever()
'''


@pytest.fixture
def setup(tmp_path):
    record = tmp_path / "record"
    record.mkdir()
    (tmp_path / "fake_engine.py").write_text(FAKE_ENGINE)
    (tmp_path / "fake_service.py").write_text(FAKE_SERVICE)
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

        def service_command(python, port):
            return [str(python), str(tmp_path / "fake_service.py"), str(record), str(port), service_mode]

        values = dict(
            engine_server=server, model=model, model_id="invented-model-id", context=16384,
            python=Path(sys.executable), backend_root=ROOT, site_packages=None,
            runtime=paths.private_dir(tmp_path / "run"), logs=paths.private_dir(tmp_path / "logs"),
            service_port=None, environ=environ, threads=2, engine_timeout=20, service_timeout=30,
            engine_command=engine_command, service_command=service_command)
        values.update(overrides)
        return Settings(**values)

    return make, record, tmp_path


def _json(path: Path) -> dict:
    return json.loads(path.read_text())


def test_start_hands_over_keys_and_environment_then_stops_in_order(setup):
    make, record, tmp = setup
    with Launcher(make()) as running:
        runtime = tmp / "run"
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
    assert "--no-webui" in argv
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
    for gone in ("PYTHONPATH", "HARBOR_LAUNCH_NONCE", "HARBOR_LOCAL_OMLX_KEY", "HARBOR_CREDENTIAL_PIPE"):
        assert gone not in env
    assert env["HARBOR_HOME"] == str(tmp / "data")
    assert service["cwd"] == str(ROOT)
    assert service["engine_status"] == 200
    assert running.service_port not in launcher.RESERVED_PORTS

    # Stopped: service first, then the engine; no key left behind.
    assert (record / "events").read_text().splitlines() == ["service-stopped", "engine-stopped"]
    assert not key_file.exists()
    for pid in (engine_pid, service_pid):
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_file_delivery_writes_a_private_app_key(setup, monkeypatch):
    make, record, tmp = setup
    seen = {}

    def spawn(self, command, **kw):
        env = kw["env"]
        if "HARBOR_APP_KEY_FILE" in env:
            path = Path(env["HARBOR_APP_KEY_FILE"])
            seen.update(mode=stat.S_IMODE(path.stat().st_mode), key=path.read_text().strip(),
                        pipe="HARBOR_CREDENTIAL_PIPE" in env)
            raise LaunchError("stop here")
        return original(self, command, **kw)

    original = Launcher._spawn
    monkeypatch.setattr(Launcher, "_spawn", spawn)
    running = Launcher(make(app_key_delivery="file"))
    with pytest.raises(LaunchError, match="stop here"):
        running.start()
    assert seen == {"mode": 0o600, "key": running.app_key, "pipe": False}
    assert not (tmp / "run" / "app.key").exists()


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
    stranger = ThreadingHTTPServer(("127.0.0.1", 0), _SlowHealthy)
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
    frame = launcher.credential_frame(pid=1234, app_key="f" * 64, generation="absent")
    assert frame[:8] == b"HRBRCP1\n"
    body = frame[12:]
    assert int.from_bytes(frame[8:12], "big") == len(body)
    assert json.loads(body) == {"app_key": "f" * 64, "credentials": {}, "generation": "absent",
                                "pid": 1234, "role": "primary", "uid": os.getuid(), "version": 1}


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
    assert paths.runtime_dir(env) == tmp_path / "data" / "run"
    assert stat.S_IMODE((tmp_path / "data" / "run").stat().st_mode) == 0o700


def test_data_root_and_service_port_choice(tmp_path):
    home = {"HOME": str(tmp_path)}
    assert paths.data_root(home) == tmp_path / ".moe"
    assert paths.is_real_data_root(home)
    assert paths.is_real_data_root({**home, "HARBOR_HOME": str(tmp_path / ".moe")})
    assert not paths.is_real_data_root({**home, "HARBOR_HOME": str(tmp_path / "other")})
    assert not paths.is_real_data_root({**home, "HARBOR_SANDBOX_HOME": "1"})
    assert paths.model_dir({**home, "HARBOR_MODEL_DIR": str(tmp_path / "cache")}) == tmp_path / "cache"
    assert paths.model_dir(home) == tmp_path / ".moe" / "engine" / "models"


def test_free_port_skips_reserved_ports():
    assert launcher.free_port() not in launcher.RESERVED_PORTS


def test_source_checkout_layout():
    layout = paths.layout({"HARBOR_ENGINE_DIR": "/opt/invented/llama"})
    assert not layout.packaged
    assert layout.backend_root == ROOT
    assert layout.engine_server == Path("/opt/invented/llama/llama-server")
    assert layout.lock().model_id == "gemma-4-E2B-it-qat-q4_0"
