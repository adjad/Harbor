"""Phone gateway on Linux. Hermetic: fake tailscale, hostnamectl, systemctl, segno and
sockets; HARBOR_HOME and XDG_CONFIG_HOME in tmp_path, and XDG_RUNTIME_DIR a short private
folder of its own, so the phone's socket (service/linux/phone_socket.py) is placed there; no
real program is run, no port is opened, and nothing under the real home is touched. All
values are invented. The socket checks with no `linux` fixture are the Mac's, and pin it."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
import types
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from service import hostplatform
from service.linux import phone_socket
from service.phone_gateway import __main__ as cli
from service.phone_gateway import backend as backend_mod
from service.phone_gateway import linux_setup, tailscale, unit
from service.phone_gateway import qr as qrmod
from service.phone_gateway.app import create_app
from service.phone_gateway.store import DeviceStore, hash_token, new_token



def own() -> str:
    """The one backend the gateway takes on Linux: Harbor's phone socket, where it is now."""
    return backend_mod.default_backend()
READY = tailscale.TailscaleStatus(tailscale.READY, "Tailscale is ready.", ip="100.101.102.103",
                                  name="laptop.tail1234.ts.net")


@pytest.fixture
def linux(tmp_path, monkeypatch):
    """Linux with the service's phone socket (service/linux/phone_socket.py) placed in a short
    private runtime folder: a socket's name has a length limit."""
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(backend_mod, "LINUX_HAS_SOCKET", True)
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path / "moe"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    try:
        holder = tempfile.TemporaryDirectory(prefix="hp-", dir="/tmp")     # short: a socket's name has a limit
    except OSError:
        pytest.skip("needs a short folder for sockets under /tmp (refused by this sandbox)")
    with holder as run:
        os.chmod(run, 0o700)
        monkeypatch.setenv("XDG_RUNTIME_DIR", os.path.realpath(run))
        assert phone_socket.path() == Path(os.path.realpath(run)) / "harbor-phone" / "phone.sock"
        yield tmp_path


@pytest.fixture
def mac(monkeypatch):
    """The Mac's socket rules, which these tests describe, also on Linux."""
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)


def make_phone_socket(mode=0o700) -> str:
    """Harbor's phone socket, as the service makes it; `mode` for its own folder."""
    where = phone_socket.make_folder()
    os.chmod(where.parent, mode)
    server = socket.socket(socket.AF_UNIX)
    try:
        server.bind(os.fspath(where))
    except PermissionError:
        where.write_text("")
        _FAKE_SOCKETS.add(os.fspath(where))
    finally:
        server.close()
    return os.fspath(where)


def _boom(*a, **k):
    raise AssertionError("a real program was run")


@pytest.fixture(autouse=True)
def no_real_programs(monkeypatch):
    monkeypatch.setattr(subprocess, "run", _boom)
    monkeypatch.setattr(subprocess, "Popen", _boom)


class FakeSystemctl:
    def __init__(self):
        self.calls: list[tuple[str, ...]] = []
        self.fail: dict[str, tuple[int, str]] = {}
        self.active = "active"

    def __call__(self, *args, timeout=20.0):
        self.calls.append(args)
        if args[0] in self.fail:
            return self.fail[args[0]]
        if args[0] == "is-active":
            return 0, self.active
        return 0, ""


@pytest.fixture
def systemctl(monkeypatch):
    fake = FakeSystemctl()
    monkeypatch.setattr(unit, "_systemctl", fake)
    monkeypatch.setattr(unit, "systemd_available", lambda: True)
    return fake


@pytest.fixture
def setup(linux, systemctl, monkeypatch):
    monkeypatch.setattr(tailscale, "status", lambda timeout=8.0: READY)
    monkeypatch.setattr(cli, "_computer_name", lambda: "Hollis's laptop")
    monkeypatch.setattr(linux_setup, "_arm_timer", lambda: None)
    linux_setup._cache.update(at=None, tailscale=None, unit=None)
    return linux


# ------------------------------------------------------------------ tailscale

def run_with(monkeypatch, stdout="", returncode=0, stderr="", binary="/fake/tailscale", raises=None):
    monkeypatch.setattr(tailscale, "find_binary", lambda: binary)

    def fake(args, **kwargs):
        assert args[0] == binary and kwargs.get("timeout")
        if raises:
            raise raises
        return subprocess.CompletedProcess(args, returncode, stdout, stderr)

    monkeypatch.setattr(subprocess, "run", fake)


def ts_json(state, ips=("100.101.102.103", "fd7a:115c::1"), dns="laptop.tail1234.ts.net."):
    return json.dumps({"BackendState": state, "Self": {"TailscaleIPs": list(ips), "DNSName": dns}})


def test_status_not_installed(monkeypatch):
    monkeypatch.setattr(tailscale, "find_binary", lambda: None)
    s = tailscale.status()
    assert s.state == tailscale.NOT_INSTALLED and "installed" in s.message


def test_status_not_running_when_the_daemon_does_not_answer(monkeypatch):
    run_with(monkeypatch, stdout="", returncode=1, stderr="failed to connect to local tailscaled")
    assert tailscale.status().state == tailscale.NOT_RUNNING
    run_with(monkeypatch, raises=subprocess.TimeoutExpired("tailscale", 8))
    assert tailscale.status().state == tailscale.NOT_RUNNING


@pytest.mark.parametrize("state", ["Stopped", "Starting", "NoState"])
def test_status_not_running_states(monkeypatch, state):
    run_with(monkeypatch, stdout=ts_json(state))
    assert tailscale.status().state == tailscale.NOT_RUNNING


@pytest.mark.parametrize("state", ["NeedsLogin", "NeedsMachineAuth"])
def test_status_signed_out(monkeypatch, state):
    run_with(monkeypatch, stdout=ts_json(state, ips=()))
    s = tailscale.status()
    assert s.state == tailscale.SIGNED_OUT and s.ip is None


def test_status_ready_has_address_and_name(monkeypatch):
    run_with(monkeypatch, stdout=ts_json("Running"))
    s = tailscale.status()
    assert (s.state, s.ip, s.name) == (tailscale.READY, "100.101.102.103", "laptop.tail1234.ts.net")


@pytest.mark.parametrize("ips", [(), ("192.168.1.5",), ("0.0.0.0",), ("fd7a:115c::1",), ("100.128.0.1",)])
def test_status_is_never_ready_without_a_tailscale_address(monkeypatch, ips):
    run_with(monkeypatch, stdout=ts_json("Running", ips=ips))
    assert tailscale.status().state != tailscale.READY


def test_status_access_denied_says_what_to_do(monkeypatch):
    run_with(monkeypatch, returncode=1, stderr="Access denied: status access denied")
    assert "operator" in tailscale.status().message


def test_linux_fallback_paths(linux, monkeypatch):
    monkeypatch.setattr(tailscale.shutil, "which", lambda name: None)
    seen = []
    monkeypatch.setattr(tailscale.os, "access", lambda p, mode: seen.append(p) or p == "/usr/sbin/tailscale")
    assert tailscale.find_binary() == "/usr/sbin/tailscale"
    assert "/usr/bin/tailscale" in seen and "/Applications/Tailscale.app/Contents/MacOS/Tailscale" not in seen


def test_mac_fallback_paths_unchanged(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(tailscale.shutil, "which", lambda name: None)
    seen = []
    monkeypatch.setattr(tailscale.os, "access", lambda p, mode: seen.append(p) and False)
    tailscale.find_binary()
    assert seen == list(tailscale._CANDIDATES)


def test_bind_refusal_on_linux_says_why(linux, monkeypatch):
    monkeypatch.setattr(tailscale, "_run", lambda a, timeout=8.0: None)
    monkeypatch.setattr(tailscale, "status", lambda timeout=8.0: tailscale.TailscaleStatus(
        tailscale.SIGNED_OUT, "Tailscale is running but you're signed out."))
    with pytest.raises(tailscale.BindError, match="signed out"):
        tailscale.resolve_bind_host(None)
    with pytest.raises(tailscale.BindError):
        tailscale.resolve_bind_host("0.0.0.0")


# --------------------------------------------------------------- computer name

def test_computer_name_prefers_the_pretty_name(linux, monkeypatch):
    monkeypatch.setattr(cli.shutil, "which", lambda n: "/usr/bin/hostnamectl")

    def fake(args, **kw):
        assert args == ["/usr/bin/hostnamectl", "--pretty"]
        return subprocess.CompletedProcess(args, 0, "Hollis's laptop\n", "")

    monkeypatch.setattr(subprocess, "run", fake)
    assert cli._computer_name() == "Hollis's laptop"


def test_computer_name_falls_back_to_the_host_name(linux, monkeypatch):
    monkeypatch.setattr(cli.shutil, "which", lambda n: None)
    monkeypatch.setattr(subprocess, "run", lambda a, **k: subprocess.CompletedProcess(a, 0, "\n", ""))
    monkeypatch.setattr(socket, "gethostname", lambda: "plain-host")
    assert cli._computer_name() == "plain-host"
    monkeypatch.setattr(subprocess, "run", lambda a, **k: (_ for _ in ()).throw(FileNotFoundError()))
    assert cli._computer_name() == "plain-host"


def test_mac_name_still_uses_scutil(monkeypatch):
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)
    monkeypatch.setattr(subprocess, "run", lambda a, **k: subprocess.CompletedProcess(a, 0, "Test Mac\n", ""))
    assert cli._computer_name() == "Test Mac"


def test_linux_pair_messages_do_not_mention_swift_or_a_mac(linux, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(tailscale, "tailscale_ipv4", lambda: "100.64.0.9")
    monkeypatch.setattr(tailscale, "magicdns_name", lambda: None)
    monkeypatch.setattr(cli, "_computer_name", lambda: "laptop")
    monkeypatch.setattr(qrmod, "_segno_matrix", lambda text: None)
    assert cli.main(["pair"]) == 0
    out = capsys.readouterr().out
    assert "segno" in out and "harbor-pair://v1?host=100.64.0.9" in out
    assert "Swift" not in out and "Mac" not in out
    monkeypatch.setattr(tailscale, "tailscale_ipv4", lambda: None)
    monkeypatch.setattr(tailscale, "status", lambda timeout=8.0: tailscale.TailscaleStatus(
        tailscale.NOT_INSTALLED, "Tailscale isn't installed."))
    assert cli.main(["pair"]) == 2
    assert "isn't installed" in capsys.readouterr().err


# ------------------------------------------------------------------------- qr

class FakeCode:
    matrix = ((1, 0, 1), (0, 1, 0), (1, 0, 1))


def fake_segno(monkeypatch, made):
    module = types.ModuleType("segno")

    def make(text, **kwargs):
        made.append((text, kwargs))
        return FakeCode()

    module.make = make
    monkeypatch.setitem(sys.modules, "segno", module)


def test_linux_qr_uses_segno_and_halfblocks(linux, monkeypatch):
    made = []
    fake_segno(monkeypatch, made)
    art = qrmod.render_qr("harbor-pair://v1?token=invented", color=False)
    assert made[0][0] == "harbor-pair://v1?token=invented" and art
    assert art == qrmod.render_halfblocks([[True, False, True], [False, True, False], [True, False, True]],
                                          color=False)


def test_matrix_text_is_rows_of_zero_and_one_without_a_border(linux, monkeypatch):
    fake_segno(monkeypatch, [])
    assert qrmod.matrix_text("anything") == "101\n010\n101"


def test_qr_without_segno_is_unavailable_and_says_so(linux, monkeypatch):
    monkeypatch.setitem(sys.modules, "segno", None)      # makes the import fail
    assert qrmod.render_qr("x") is None and qrmod.matrix_text("x") is None
    reason = qrmod.unavailable_reason()
    assert "segno" in reason and "Swift" not in reason


def test_qr_failure_inside_segno_is_unavailable(linux, monkeypatch):
    module = types.ModuleType("segno")
    module.make = lambda *a, **k: (_ for _ in ()).throw(ValueError("too long"))
    monkeypatch.setitem(sys.modules, "segno", module)
    assert qrmod.render_qr("x") is None


def test_qr_never_writes_or_logs_the_text(linux, monkeypatch, tmp_path, caplog):
    fake_segno(monkeypatch, [])
    monkeypatch.chdir(tmp_path)
    secret = "harbor-pair://v1?token=SECRET-INVENTED"
    with caplog.at_level(logging.DEBUG):
        qrmod.matrix_text(secret)
        qrmod.render_qr(secret)
    assert secret not in caplog.text and list(tmp_path.iterdir()) == []


def test_real_segno_makes_a_scannable_square(linux):
    segno = pytest.importorskip("segno")
    text = qrmod.matrix_text("harbor-pair://v1?host=a&ip=100.64.0.1&port=8799&token=abc&mac=b")
    rows = text.split("\n")
    assert len(rows) == len(rows[0]) >= 21 and set(text) <= {"0", "1", "\n"}
    assert rows[0][:7] == "1111111"          # the finder pattern sits in the corner
    assert segno


# -------------------------------------------------------------------- backend

_FAKE_SOCKETS: set[str] = set()


@pytest.fixture(autouse=True)
def fake_socket_files(monkeypatch):
    """Some sandboxes refuse to bind a Unix socket. make_socket then leaves a plain file
    and the checks see it as a socket, so the tests do not depend on that."""
    real = os.lstat
    _FAKE_SOCKETS.clear()

    def lstat(path, *args, **kwargs):
        info = real(path, *args, **kwargs)
        if os.fspath(path) in _FAKE_SOCKETS:
            fields = list(info)[:10]
            fields[0] = (fields[0] & 0o7777) | 0o140000
            return os.stat_result(fields)
        return info

    monkeypatch.setattr(os, "lstat", lstat)


def make_socket(directory: Path, mode=0o700) -> str:
    directory.mkdir()
    os.chmod(directory, mode)
    path = str(directory / "b.sock")
    here = os.getcwd()
    server = socket.socket(socket.AF_UNIX)
    try:
        os.chdir(directory)          # a short relative name keeps clear of the path-length limit
        server.bind("b.sock")
    except PermissionError:
        Path(path).write_text("")
        _FAKE_SOCKETS.add(path)
    finally:
        os.chdir(here)
        server.close()
    return path


def test_parse_backend_forms(mac):
    assert backend_mod.parse_backend("http://127.0.0.1:8765/").url == "http://127.0.0.1:8765"
    parsed = backend_mod.parse_backend("unix:/run/user/1000/harbor/backend.sock")
    assert parsed.socket_path == "/run/user/1000/harbor/backend.sock" and parsed.url == "http://127.0.0.1:8765"
    for bad in ("unix:", "unix:relative.sock", "unix:/a/../b.sock", "unix:/a//b.sock", "http://example.com",
                "unix:/a\0b"):
        with pytest.raises(ValueError):
            backend_mod.parse_backend(bad)


def test_good_socket_is_accepted(mac, tmp_path):
    path = make_socket(tmp_path.resolve() / "run")
    backend_mod.check_unix_socket(path)
    create_app(state=tmp_path / "pg", backend=f"unix:{path}", transport=httpx.MockTransport(lambda r: None))


def test_socket_in_an_open_folder_is_refused(mac, tmp_path):
    for mode in (0o750, 0o705, 0o755):
        path = make_socket(tmp_path.resolve() / f"d{mode}", mode)
        with pytest.raises(ValueError, match="folder"):
            backend_mod.check_unix_socket(path)
        with pytest.raises(ValueError):
            create_app(state=tmp_path / "pg", backend=f"unix:{path}")


def test_a_link_or_a_plain_file_is_not_a_socket(mac, tmp_path):
    base = tmp_path.resolve()
    good = make_socket(base / "run")
    link = base / "run" / "link.sock"
    link.symlink_to(good)
    with pytest.raises(ValueError, match="not a socket"):
        backend_mod.check_unix_socket(str(link))
    plain = base / "run" / "plain"
    plain.write_text("x")
    with pytest.raises(ValueError, match="not a socket"):
        backend_mod.check_unix_socket(str(plain))


def test_a_linked_folder_is_refused(mac, tmp_path):
    base = tmp_path.resolve()
    make_socket(base / "real")
    (base / "alias").symlink_to(base / "real")
    with pytest.raises(ValueError, match="link"):
        backend_mod.check_unix_socket(str(base / "alias" / "b.sock"))


def test_a_socket_owned_by_someone_else_is_refused(mac, tmp_path, monkeypatch):
    path = make_socket(tmp_path.resolve() / "run")
    monkeypatch.setattr(os, "getuid", lambda: os.stat(path).st_uid + 1)
    with pytest.raises(ValueError):
        backend_mod.check_unix_socket(path)


def test_a_missing_socket_waits_for_the_service(mac, tmp_path):
    folder = tmp_path.resolve() / "run"
    folder.mkdir(mode=0o700)
    path = str(folder / "b.sock")
    create_app(state=tmp_path / "pg", backend=f"unix:{path}")            # allowed at start
    with pytest.raises(ValueError, match="isn't there"):
        backend_mod.check_unix_socket(path)


def test_a_missing_folder_waits_too_and_one_made_by_someone_else_is_refused(mac, tmp_path):
    """After a restart the folder isn't there until Harbor runs."""
    folder = tmp_path.resolve() / "run" / "harbor-phone"
    path = str(folder / "b.sock")
    create_app(state=tmp_path / "pg", backend=f"unix:{path}")
    transport = backend_mod.CheckedUnixTransport(path)
    request = httpx.Request("GET", "http://127.0.0.1:8765/mode")

    def ask():
        with pytest.raises(httpx.ConnectError) as refused:
            asyncio.run(transport.handle_async_request(request))
        return str(refused.value)
    assert "isn't there yet" in ask()
    folder.parent.mkdir()
    make_socket(folder, 0o755)                      # it turned up, but others can open it
    assert "closed to everyone else" in ask()
    with pytest.raises(ValueError, match="closed to everyone else"):
        create_app(state=tmp_path / "pg", backend=f"unix:{path}")


def test_transport_rechecks_before_each_request(mac, tmp_path):
    path = make_socket(tmp_path.resolve() / "run")
    transport = backend_mod.CheckedUnixTransport(path)
    os.unlink(path)
    _FAKE_SOCKETS.discard(path)
    Path(path).write_text("not a socket")
    request = httpx.Request("GET", "http://127.0.0.1:8765/mode")
    with pytest.raises(httpx.ConnectError, match="not a socket"):
        asyncio.run(transport.handle_async_request(request))


def test_unix_backend_keeps_host_header_and_link_key(mac, tmp_path, monkeypatch):
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path / "moe"))
    path = make_socket(tmp_path.resolve() / "run")
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"mode": "production"})

    link = "ab" * 32
    app = create_app(state=None, backend=f"unix:{path}", transport=httpx.MockTransport(handler),
                     mac_name="Test Mac", link_key=link)
    token = new_token()
    app.state.devices.add("Test phone", token)
    with TestClient(app) as client:
        r = client.get("/phone/v1/hello", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.json()["backend"]["reachable"] is True
    assert seen[0].headers["host"] == "127.0.0.1:8765"
    assert seen[0].headers["x-harbor-gateway-key"] == link
    assert seen[0].url.path == "/mode"


def test_hello_has_host_name_on_linux_only(mac, tmp_path, monkeypatch):
    monkeypatch.setenv("HARBOR_HOME", str(tmp_path / "moe"))
    app = create_app(state=None, transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})),
                     mac_name="Hollis's laptop")
    token = new_token()
    app.state.devices.add("Test phone", token)
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(app) as client:
        monkeypatch.setattr(hostplatform, "IS_LINUX", True)
        body = client.get("/phone/v1/hello", headers=headers).json()
        assert body["mac_name"] == body["host_name"] == "Hollis's laptop"
        monkeypatch.setattr(hostplatform, "IS_LINUX", False)
        assert "host_name" not in client.get("/phone/v1/hello", headers=headers).json()


def test_serve_accepts_a_unix_backend_and_refuses_a_bad_one(linux, monkeypatch, capsys):
    import uvicorn
    started = []
    monkeypatch.setattr(uvicorn.Server, "run", lambda self, *a, **k: started.append(self.config.host))

    class Listener:
        def close(self):
            pass

    monkeypatch.setattr(socket, "create_server", lambda address, **k: Listener())
    monkeypatch.setattr(cli, "_computer_name", lambda: "laptop")
    path = make_phone_socket()
    assert cli.main(["serve", "--host", "127.0.0.1", "--backend", f"unix:{path}"]) == 0
    assert cli.main(["serve", "--host", "127.0.0.1"]) == 0          # the default is that socket
    other = make_socket(linux.resolve() / "run")                    # private and this person's, but not Harbor's
    assert cli.main(["serve", "--host", "127.0.0.1", "--backend", f"unix:{other}"]) == 2
    assert "only uses Harbor's own phone socket" in capsys.readouterr().err
    os.chmod(Path(path).parent, 0o755)
    assert cli.main(["serve", "--host", "127.0.0.1"]) == 2
    assert started == ["127.0.0.1", "127.0.0.1"]
    assert "can be changed by other accounts" in capsys.readouterr().err


# ----------------------------------------------------------------------- unit

def test_exec_quoting():
    assert unit.quote_exec_word("plain") == '"plain"'
    assert unit.quote_exec_word('a b"c\\d%e$f') == '"a b\\"c\\\\d%%e$$f"'
    with pytest.raises(ValueError):
        unit.quote_exec_word("two\nlines")


def test_render_unit_escapes_odd_paths(linux, monkeypatch):
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    monkeypatch.setenv("XDG_STATE_HOME", "/home/h b/100%")
    socket_at = "unix:/home/h b/100%/harbor/phone/phone.sock"
    assert own() == socket_at
    text = unit.render_unit(socket_at, python="/opt/py 3/100%/bin/python", root="/srv/my app/100%")
    exec_line = next(l for l in text.splitlines() if l.startswith("ExecStart="))
    assert exec_line == ('ExecStart="/opt/py 3/100%%/bin/python" "-m" "service.phone_gateway" "serve" '
                         '"--port" "8799" "--backend" "unix:/home/h b/100%%/harbor/phone/phone.sock"')
    assert "WorkingDirectory=/srv/my app/100%%" in text
    assert f'Environment="HARBOR_HOME={linux / "moe"}"' in text
    assert 'Environment="XDG_STATE_HOME=/home/h b/100%%"' in text and "XDG_RUNTIME_DIR" not in text


def test_the_unit_looks_where_the_service_listens(linux):
    """The gateway works out the socket's place from these, as the service does."""
    text = unit.render_unit(own(), python=sys.executable)
    assert f'Environment="XDG_RUNTIME_DIR={os.environ["XDG_RUNTIME_DIR"]}"' in text
    assert f'Environment="XDG_STATE_HOME={os.environ["XDG_STATE_HOME"]}"' in text
    assert f'"--backend" "{own()}"' in text


def test_render_unit_policy(linux):
    text = unit.render_unit(own(), python=sys.executable)
    assert "Restart=on-failure" in text and "RestartSec=20" in text
    assert "StartLimitIntervalSec=0" in text and "StartLimitBurst" not in text
    assert "WantedBy=default.target" in text
    for forbidden in ("token", "key", "secret", "Authorization"):
        assert forbidden not in text.lower().replace("homekey", "")
    with pytest.raises(ValueError):
        unit.render_unit("http://127.0.0.1:8765", python=sys.executable)
    with pytest.raises(ValueError):
        unit.render_unit(own(), python="python")


def test_unit_dir_follows_xdg(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    assert unit.unit_path() == tmp_path / "cfg" / "systemd" / "user" / "harbor-phone-gateway.service"
    monkeypatch.setenv("XDG_CONFIG_HOME", "relative/dir")      # the spec says to ignore it
    assert unit.unit_dir() == Path.home() / ".config" / "systemd" / "user"
    monkeypatch.delenv("XDG_CONFIG_HOME")
    assert unit.unit_dir() == Path.home() / ".config" / "systemd" / "user"


def test_install_writes_atomically_then_enables(linux, systemctl):
    result = unit.install(own())
    assert result.ok
    path = unit.unit_path()
    assert path.is_file() and (path.stat().st_mode & 0o777) == 0o600
    assert [p.name for p in path.parent.iterdir()] == [unit.UNIT_NAME]        # no temp file left
    names = [c[0] for c in systemctl.calls]
    assert names == ["daemon-reload", "enable", "restart"]
    assert systemctl.calls[1] == ("enable", "--now", unit.UNIT_NAME)
    systemctl.calls.clear()
    assert unit.install(own()).ok
    assert [c[0] for c in systemctl.calls] == ["enable"]                      # unchanged: no reload


def test_install_without_systemd_writes_nothing(linux, monkeypatch):
    monkeypatch.setattr(unit, "systemd_available", lambda: False)
    result = unit.install(own())
    assert not result.ok and "systemd" in result.message
    assert not unit.unit_path().exists() and not unit.unit_dir().exists()


def test_install_refuses_a_bad_backend_before_writing(linux, systemctl):
    assert not unit.install("http://example.com").ok
    assert not unit.unit_path().exists() and systemctl.calls == []


def test_install_reports_a_missing_user_session(linux, systemctl):
    systemctl.fail["enable"] = (1, "Failed to connect to bus: No medium found")
    result = unit.install(own())
    assert not result.ok and "user session" in result.message


def test_install_timeout_is_a_sentence(linux, systemctl):
    systemctl.fail["enable"] = (124, "timed out")
    assert "too long" in unit.install(own()).message


def test_remove_stops_disables_and_deletes(linux, systemctl):
    unit.install(own())
    systemctl.calls.clear()
    assert unit.remove().ok
    assert systemctl.calls[0] == ("disable", "--now", unit.UNIT_NAME)
    assert not unit.unit_path().exists()


def test_remove_keeps_the_file_when_it_cannot_stop_the_service(linux, systemctl):
    unit.install(own())
    systemctl.fail["disable"] = (1, "Failed to connect to bus")
    assert not unit.remove().ok and unit.unit_path().exists()
    systemctl.fail["disable"] = (1, "Unit file harbor-phone-gateway.service does not exist.")
    assert unit.remove().ok and not unit.unit_path().exists()


def test_systemctl_is_an_argument_list_with_a_timeout(monkeypatch):
    monkeypatch.setattr(unit.shutil, "which", lambda n: "/usr/bin/systemctl")
    seen = {}

    def fake(args, **kw):
        seen.update(args=args, **kw)
        return subprocess.CompletedProcess(args, 0, "active\n", "")

    monkeypatch.setattr(subprocess, "run", fake)
    assert unit.state() == "active"
    assert seen["args"] == ["/usr/bin/systemctl", "--user", "is-active", unit.UNIT_NAME]
    assert seen["timeout"] and not seen.get("shell")
    monkeypatch.setattr(unit.shutil, "which", lambda n: None)
    assert unit.state() == "unknown"


# ---------------------------------------------------------------- linux_setup

def parse(url):
    parts = urlsplit(url)
    return parts, {k: v[0] for k, v in parse_qs(parts.query).items()}


def test_status_runs_no_program_and_reports_before_a_refresh(setup, monkeypatch):
    monkeypatch.setattr(subprocess, "run", _boom)
    monkeypatch.setattr(unit, "systemd_available", lambda: True)
    s = linux_setup.status()
    assert s["tailscale"] is None and s["stale"] and s["devices"] == 0 and not s["ready"]


def test_refresh_then_status(setup, systemctl):
    s = linux_setup.refresh()
    assert s["ready"] and s["message"] == "Ready to pair a phone." and not s["stale"]
    assert s["tailscale"]["name"] == "laptop.tail1234.ts.net"
    linux_setup.start_pairing("Test phone")
    s = linux_setup.refresh()
    assert s["devices"] == 1 and s["waiting"] == 1 and s["service"]["state"] == "active"
    assert s["message"] == "The phone link is running."
    systemctl.active = "failed"
    assert "isn't running" in linux_setup.refresh()["message"]


def test_status_explains_tailscale_problems(setup, monkeypatch):
    monkeypatch.setattr(tailscale, "status", lambda timeout=8.0: tailscale.TailscaleStatus(
        tailscale.SIGNED_OUT, "Tailscale is running but you're signed out."))
    s = linux_setup.refresh()
    assert not s["ready"] and "signed out" in s["message"]


def test_start_pairing_returns_the_link_once(setup, systemctl, caplog):
    with caplog.at_level(logging.DEBUG):
        result = linux_setup.start_pairing("Hollis's iPhone")
    parts, q = parse(result["url"])
    assert (parts.scheme, parts.netloc) == ("harbor-pair", "v1")
    assert q["host"] == "laptop.tail1234.ts.net" and q["ip"] == "100.101.102.103"
    assert q["port"] == "8799" and q["mac"] == "Hollis's laptop"
    assert result["expires_in"] == int(linux_setup.PAIR_WINDOW_S) and result["service_ok"]
    token = q["token"]
    state = setup / "moe" / "phone_gateway"
    stored = json.loads((state / "devices.json").read_text())
    assert stored[0]["token_sha256"] == hash_token(token)
    # The secret is nowhere on disk, in a log, or in anything a later call returns.
    for path in (setup / "moe").rglob("*"):
        if path.is_file():
            assert token not in path.read_text(errors="ignore"), path
    assert token not in caplog.text
    assert token not in unit.unit_path().read_text()
    later = json.dumps([linux_setup.devices(), linux_setup.status(), linux_setup.refresh()])
    assert token not in later and stored[0]["token_sha256"] not in later and "harbor-pair" not in later
    assert (state / "pairing-pending.json").stat().st_mode & 0o077 == 0


def test_pairing_sets_up_the_unit_only_after_the_device_exists(setup, systemctl):
    assert not unit.unit_path().exists()
    result = linux_setup.start_pairing("Test phone")
    assert result["service_ok"] and "--backend" in unit.unit_path().read_text()
    assert f'"{own()}"' in unit.unit_path().read_text()


def test_nothing_is_written_when_tailscale_is_not_ready(setup, systemctl, monkeypatch):
    monkeypatch.setattr(tailscale, "status", lambda timeout=8.0: tailscale.TailscaleStatus(
        tailscale.NOT_INSTALLED, "Tailscale isn't installed."))
    with pytest.raises(linux_setup.SetupError, match="isn't installed"):
        linux_setup.start_pairing("Test phone")
    assert not (setup / "moe" / "phone_gateway" / "devices.json").exists()
    assert not unit.unit_dir().exists() and systemctl.calls == []


@pytest.mark.parametrize("name", ["", "   ", "x" * 65, "bad\x07name"])
def test_bad_names_are_refused_before_anything_happens(setup, systemctl, name):
    with pytest.raises(linux_setup.SetupError):
        linux_setup.start_pairing(name)
    assert systemctl.calls == [] and not unit.unit_dir().exists()


def test_a_bad_socket_backend_is_refused_up_front(setup, systemctl):
    path = make_phone_socket(0o755)                 # Harbor's place, but others can open the folder
    with pytest.raises(linux_setup.SetupError, match="can be changed by other accounts"):
        linux_setup.start_pairing("Test phone")
    other = make_socket(setup.resolve() / "run")
    with pytest.raises(linux_setup.SetupError, match="own phone socket"):
        linux_setup.start_pairing("Test phone", backend=f"unix:{other}")
    assert path and not (setup / "moe" / "phone_gateway" / "devices.json").exists()


def test_a_failed_unit_rolls_the_pairing_back(setup, systemctl):
    systemctl.fail["enable"] = (1, "Failed to connect to bus")
    with pytest.raises(linux_setup.SetupError, match="user session"):
        linux_setup.start_pairing("Test phone")
    assert DeviceStore(setup / "moe" / "phone_gateway").devices() == []
    assert not unit.unit_path().exists()
    assert linux_setup._read_pending() == {}


def test_without_systemd_pairing_still_works_with_a_warning(setup, monkeypatch):
    monkeypatch.setattr(unit, "systemd_available", lambda: False)
    result = linux_setup.start_pairing("Test phone")
    assert result["url"].startswith("harbor-pair://") and not result["service_ok"]
    assert "systemd" in result["service"] and not unit.unit_dir().exists()


def test_devices_lists_no_secrets_and_marks_waiting(setup):
    linux_setup.start_pairing("Test phone")
    (d,) = linux_setup.devices()
    assert set(d) == {"id", "name", "created_at", "last_seen", "waiting", "unused_90_days"}
    assert d["waiting"] is True and d["name"] == "Test phone"


def test_revoking_the_last_phone_removes_the_unit(setup, systemctl):
    a = linux_setup.start_pairing("One")["device_id"]
    b = linux_setup.start_pairing("Two")["device_id"]
    systemctl.calls.clear()
    out = linux_setup.revoke(a)
    assert out["revoked"] and unit.unit_path().exists() and systemctl.calls == []
    out = linux_setup.revoke(b)
    assert out["revoked"] and out["service_ok"] and not unit.unit_path().exists()
    assert ("disable", "--now", unit.UNIT_NAME) in systemctl.calls
    assert linux_setup.revoke("ffffffff")["revoked"] is False
    with pytest.raises(linux_setup.SetupError):
        linux_setup.revoke("")


def test_a_phone_that_never_connects_is_removed_after_the_window(setup, systemctl, monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(linux_setup, "_wall", lambda: now[0])
    device_id = linux_setup.start_pairing("Never scanned")["device_id"]
    now[0] += linux_setup.PAIR_WINDOW_S - 1
    assert linux_setup.sweep() == 0 and len(linux_setup.devices()) == 1
    now[0] += 2
    assert linux_setup.sweep() == 1
    store = DeviceStore(setup / "moe" / "phone_gateway")
    assert store.devices() == [] and not unit.unit_path().exists()
    assert device_id not in linux_setup._read_pending()


def test_a_phone_that_connected_is_kept(setup, monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(linux_setup, "_wall", lambda: now[0])
    device_id = linux_setup.start_pairing("Scanned")["device_id"]
    DeviceStore(setup / "moe" / "phone_gateway").touch(device_id)       # the gateway's last_seen record
    now[0] += 10 * linux_setup.PAIR_WINDOW_S
    assert linux_setup.sweep() == 0
    assert len(linux_setup.devices()) == 1 and unit.unit_path().exists()
    assert linux_setup._read_pending() == {}


def test_a_phone_paired_from_the_command_line_is_not_swept(setup, monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(linux_setup, "_wall", lambda: now[0])
    store = DeviceStore(setup / "moe" / "phone_gateway")
    store.add("By hand", new_token())
    now[0] += 100 * linux_setup.PAIR_WINDOW_S
    assert linux_setup.sweep() == 0 and len(store.devices()) == 1


def test_devices_sweeps_expired_pairings(setup, monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(linux_setup, "_wall", lambda: now[0])
    linux_setup.start_pairing("Never scanned")
    now[0] += linux_setup.PAIR_WINDOW_S + 1
    assert linux_setup.devices() == []


def test_the_timer_is_armed_for_a_little_past_the_window(linux, systemctl, monkeypatch):
    monkeypatch.setattr(tailscale, "status", lambda timeout=8.0: READY)
    monkeypatch.setattr(cli, "_computer_name", lambda: "laptop")
    started = []

    class FakeTimer:
        daemon = False

        def __init__(self, delay, fn):
            started.append(delay)

        def start(self):
            pass

    monkeypatch.setattr(linux_setup.threading, "Timer", FakeTimer)
    linux_setup.start_pairing("Test phone")
    assert started and started[0] > linux_setup.PAIR_WINDOW_S


def test_the_gateway_refuses_a_phone_that_came_too_late(setup):
    """With nothing left running to remove it, an unused pairing still stops working."""
    import time
    token = parse(linux_setup.start_pairing("Test phone")["url"])[1]["token"]
    store = DeviceStore(setup / "moe" / "phone_gateway")
    late = time.time() + linux_setup.PAIR_WINDOW_S + 60
    assert store.match(hash_token(token)) and not store.match(hash_token(token), late)
    assert store.ping_proofs("ab" * 16, late) == []
    # One that did connect in time keeps working.
    store.touch(store.devices()[0]["id"])
    assert store.match(hash_token(token), late)


# ------------------------------------------------------------- not on Linux yet

def test_nothing_about_the_phone_link_starts_on_linux_yet(setup, systemctl, monkeypatch, capsys):
    """Another account's program could be listening on Harbor's port while Harbor isn't, and
    would be handed the link key and the phone's questions."""
    from service import gateway_link
    monkeypatch.setattr(backend_mod, "LINUX_HAS_SOCKET", False)
    monkeypatch.setattr(socket, "create_server", _boom)
    monkeypatch.setattr(gateway_link, "start_secret", _boom)
    here = make_socket(setup.resolve() / "run")
    for chosen in ([], ["--backend", "http://127.0.0.1:8775"], ["--backend", f"unix:{here}"]):
        assert cli.main(["serve", "--host", "127.0.0.1", *chosen]) == 2
    assert cli.main(["pair"]) == 2
    with pytest.raises(linux_setup.SetupError, match="Linux"):
        linux_setup.start_pairing("Test phone")
    assert not unit.install(own()).ok and not unit.is_installed() and systemctl.calls == []
    for backend in ("http://127.0.0.1:8765", f"unix:{here}"):
        with pytest.raises(ValueError, match="Linux"):
            create_app(state=setup / "pg", backend=backend)
    assert not (setup / "moe").exists()                     # no phone saved, no link key
    assert "isn't available on Linux yet" in capsys.readouterr().err


def test_a_phone_saved_earlier_can_still_be_removed(setup, systemctl, monkeypatch):
    phone = linux_setup.start_pairing("Test phone")["device_id"]
    monkeypatch.setattr(backend_mod, "LINUX_HAS_SOCKET", False)
    assert [d["id"] for d in linux_setup.saved_devices()] == [phone]
    assert linux_setup.revoke(phone)["revoked"] and linux_setup.saved_devices() == [] and not unit.is_installed()


def test_a_port_is_never_the_backend_on_linux(linux, monkeypatch, capsys):
    """Also once the service has its socket, and before a link key is made."""
    from service import gateway_link
    monkeypatch.setattr(socket, "create_server", _boom)
    monkeypatch.setattr(gateway_link, "start_secret", _boom)
    for port in ("http://127.0.0.1:8765", "http://localhost:8775", "http://[::1]:8765"):
        with pytest.raises(ValueError, match="own phone socket"):
            backend_mod.parse_backend(port)
        assert cli.main(["serve", "--host", "127.0.0.1", "--backend", port]) == 2
        assert not unit.install(port).ok
    assert own().startswith("unix:/")                           # the default is the socket
    monkeypatch.setattr(hostplatform, "IS_LINUX", False)        # a Mac is as it was
    monkeypatch.setattr(backend_mod, "LINUX_HAS_SOCKET", False)
    assert backend_mod.linux_problem() == ""
    assert backend_mod.parse_backend("http://127.0.0.1:8765").url == "http://127.0.0.1:8765"
