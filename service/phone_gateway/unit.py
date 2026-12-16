"""The systemd user unit that keeps the phone gateway running on Linux.

Nothing here runs until a phone is paired (linux_setup.start_pairing), and the unit
is stopped, disabled and deleted when the last phone is removed. The unit holds no
secret: the gateway makes its own link key each time it starts.

Every systemctl call is an argument list with a timeout, never a shell string.
"""
from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from . import DEFAULT_PORT
from .backend import linux_problem, parse_backend

UNIT_NAME = "harbor-phone-gateway.service"
_TIMEOUT_S = 20.0
_NO_SYSTEMD = ("Harbor can't keep the phone link running because systemd isn't available here. "
               "You can run it by hand: python -m service.phone_gateway serve")
_NO_SESSION = ("Harbor can't reach your systemd user session. Log in on the desktop, "
               "or turn on lingering with \"loginctl enable-linger\".")


@dataclass(frozen=True)
class UnitResult:
    ok: bool
    message: str


def unit_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME", "")
    root = Path(base) if base and os.path.isabs(base) else Path.home() / ".config"
    return root / "systemd" / "user"


def unit_path() -> Path:
    return unit_dir() / UNIT_NAME


def is_installed() -> bool:
    return os.path.lexists(unit_path())


def systemd_available() -> bool:
    return shutil.which("systemctl") is not None


# -- text for the unit file ---------------------------------------------------

def _check_text(value: str) -> str:
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("a path or option with a line break or control character can't go in a unit")
    return value


def quote_exec_word(word: str) -> str:
    """One ExecStart word, quoted the way systemd reads it: backslash and double quote
    escaped, % doubled (a specifier), $ doubled (a variable)."""
    word = _check_text(word)
    word = word.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return f'"{word}"'


def _quote_env(assignment: str) -> str:
    # Environment= takes quotes and escapes and expands specifiers, but not variables.
    assignment = _check_text(assignment).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    return f'"{assignment}"'


def _quote_path(path: str) -> str:
    # WorkingDirectory= is one path, not split into words: only specifiers need care.
    return _check_text(path).replace("%", "%%")


def _repo_root() -> str:
    import service
    return str(Path(service.__file__).resolve().parent.parent)


def render_unit(backend: str, *, python: str | None = None, root: str | None = None,
                port: int = DEFAULT_PORT) -> str:
    """The unit's text. Raises ValueError for a backend the gateway would refuse."""
    parse_backend(backend)
    interpreter = python or sys.executable
    if not interpreter or not os.path.isabs(interpreter):
        raise ValueError("Harbor can't tell which Python to run the phone link with.")
    command = " ".join(quote_exec_word(w) for w in (
        interpreter, "-m", "service.phone_gateway", "serve", "--port", str(port), "--backend", backend))
    lines = [
        "[Unit]",
        "Description=Harbor phone gateway",
        # A laptop is often offline or without Tailscale for a long time. The gateway
        # exits at once when it has no address, so retrying every 20 s costs nothing:
        # never let systemd give up (0 turns the start limit off).
        "StartLimitIntervalSec=0",
        "",
        "[Service]",
        "Type=simple",
        f"ExecStart={command}",
        f"WorkingDirectory={_quote_path(root or _repo_root())}",
    ]
    home = os.environ.get("HARBOR_HOME")
    if home:  # not a secret: it only says where the gateway keeps its files
        lines.append(f"Environment={_quote_env('HARBOR_HOME=' + home)}")
    # The phone socket's place depends on these (service/linux/phone_socket.py). The gateway
    # runs with what the service saw, so it looks where the service listens.
    for name in ("XDG_RUNTIME_DIR", "XDG_STATE_HOME"):
        value = os.environ.get(name)
        if value and os.path.isabs(value):
            lines.append(f"Environment={_quote_env(name + '=' + value)}")
    lines += [
        "Restart=on-failure",
        "RestartSec=20",
        "NoNewPrivileges=yes",
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ]
    return "\n".join(lines)


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# -- systemctl ----------------------------------------------------------------

def _systemctl(*args: str, timeout: float = _TIMEOUT_S) -> tuple[int, str] | None:
    """(exit code, output), or None when there is no systemctl. Exit 124: timed out."""
    binary = shutil.which("systemctl")
    if binary is None:
        return None
    try:
        proc = subprocess.run([binary, "--user", *args], capture_output=True, text=True,
                              timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return 124, "timed out"
    except OSError as exc:
        return 127, str(exc)
    return proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).strip()


def _explain(action: str, code: int, output: str) -> str:
    low = output.lower()
    if "failed to connect to bus" in low or "no medium found" in low or "dbus" in low:
        return _NO_SESSION
    if code == 124:
        return f"systemd took too long to {action} the phone link."
    return f"systemd couldn't {action} the phone link."


def state() -> str:
    """systemd's word for the unit (active, inactive, failed, ...), or "unknown".
    Runs a program: call it off the event loop."""
    result = _systemctl("is-active", UNIT_NAME, timeout=5.0)
    if result is None:
        return "unknown"
    return result[1].splitlines()[0].strip() if result[1] else "unknown"


def install(backend: str, *, python: str | None = None, root: str | None = None) -> UnitResult:
    """Write the unit if it changed, then enable and start it (restart if it changed)."""
    if problem := linux_problem():
        return UnitResult(False, problem)
    try:
        text = render_unit(backend, python=python, root=root)
    except ValueError as exc:
        return UnitResult(False, str(exc))
    if not systemd_available():
        return UnitResult(False, _NO_SYSTEMD)
    path = unit_path()
    try:
        changed = not path.is_file() or path.read_text("utf-8") != text
        if changed:
            _write_atomic(path, text)
    except OSError:
        return UnitResult(False, "Harbor couldn't write the phone link's service file.")
    if changed:
        result = _systemctl("daemon-reload")
        if result and result[0] != 0:
            return UnitResult(False, _explain("reload", *result))
    result = _systemctl("enable", "--now", UNIT_NAME)
    if result is None or result[0] != 0:
        return UnitResult(False, _explain("start", *(result or (127, ""))))
    if changed:
        _systemctl("restart", UNIT_NAME)
    return UnitResult(True, "The phone link is running.")


def remove() -> UnitResult:
    """Stop, disable and delete the unit. Safe to call when nothing is installed."""
    result = _systemctl("disable", "--now", UNIT_NAME)
    if result is not None and result[0] != 0:
        low = result[1].lower()
        if not any(word in low for word in ("does not exist", "not found", "not loaded", "no such file")):
            # It may still be running: keep the file so the next try can stop it.
            return UnitResult(False, _explain("stop", *result))
    try:
        unit_path().unlink()
    except FileNotFoundError:
        pass
    except OSError:
        return UnitResult(False, "Harbor couldn't remove the phone link's service file.")
    if systemd_available():
        _systemctl("daemon-reload")
        _systemctl("reset-failed", UNIT_NAME)
    return UnitResult(True, "The phone link is turned off.")
