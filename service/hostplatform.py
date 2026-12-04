"""Which operating system this service runs on, and what that rules out.

Harbor's service is built for macOS. The Linux build runs the same service against
llama.cpp's `llama-server`, started by the Linux launcher (linux/harbor_shell). Every
Linux-only branch elsewhere is taken only when IS_LINUX is true, so a Mac never
reads the HARBOR_ENGINE_* variables below and nobody can use them to turn off the
Mac's engine check.

Standard library only: service.engine.mode and service.config import this while
they are still loading.
"""
from __future__ import annotations

import os
import platform
import re
import stat
import sys
from dataclasses import dataclass
from urllib.parse import urlsplit

IS_MACOS = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")


def intel_mac() -> bool:
    """An Intel Mac (or the Intel build under Rosetta). Linux on x86-64 is not one."""
    return IS_MACOS and platform.machine() == "x86_64"


IS_INTEL_MAC = intel_mac()

# The model id llama-server serves (its --alias) in the Linux build: Google's own
# Gemma 4 E2B QAT Q4_0 GGUF. The Mac build's E2B id (gemma-4-E2B-it-oQ4e-mtp) is the
# same logical model in different weights; the thinking rules for Gemma 4 E4B/E2B apply.
LINUX_GENERAL_MODEL = "gemma-4-E2B-it-qat-q4_0"
LINUX_DEFAULT_CONTEXT = 16384

# Tools that run Apple-only programs (osascript, open, say, pbcopy, mdfind,
# screencapture, sandbox-exec...) or drive Mac apps. On Linux they are marked
# unavailable at startup, so the model is never offered them. Mail, calendar, reminders and
# messages tools read Harbor's own caches and stay.
_NEEDS_MACOS = "needs macOS"
_NEEDS_SANDBOX = "needs macOS's sandbox, which Linux does not have yet"
MAC_ONLY_TOOLS = {
    "open_app": _NEEDS_MACOS,
    "quit_app": _NEEDS_MACOS,
    "run_applescript": _NEEDS_MACOS,
    "manage_contacts": "needs Contacts on macOS",
    "find_files": "needs Spotlight on macOS",
    "create_note": "needs Notes on macOS",
    "append_note": "needs Notes on macOS",
    "delete_note": "needs Notes on macOS",
    "text_to_speech": _NEEDS_MACOS,
    "clipboard_read": _NEEDS_MACOS,
    "clipboard_write": _NEEDS_MACOS,
    "screen_capture": _NEEDS_MACOS,
    "toggle_setting": _NEEDS_MACOS,
    "system_status": _NEEDS_MACOS,
    "list_running_apps": _NEEDS_MACOS,
    "window_control": _NEEDS_MACOS,
    # A timer rings through a macOS notification; on Linux it would ring unseen.
    "set_timer": "needs macOS notifications",
    "manage_timers": "needs macOS notifications",
    "run_shell": _NEEDS_SANDBOX,
    "use_skill": _NEEDS_SANDBOX,
    "create_tool": _NEEDS_SANDBOX,
}


def mac_only_reason(tool_name: str) -> str:
    """Why `tool_name` is unavailable on this host, or "" (always "" on macOS)."""
    return MAC_ONLY_TOOLS.get(tool_name, "") if IS_LINUX else ""


def hide_mac_only_tools() -> list[str]:
    """On Linux, mark each tool in MAC_ONLY_TOOLS unavailable, so it is never offered,
    routed or dispatched (service/tools/registry.py). The service's startup calls this;
    on macOS it does nothing. Returns the names it hid."""
    if not IS_LINUX:
        return []
    import service.skills.tools  # noqa: F401 - registers use_skill
    import service.tools  # noqa: F401 - registers every built-in tool
    from service.tools.registry import REGISTRY
    hidden = []
    for name, reason in MAC_ONLY_TOOLS.items():
        tool = REGISTRY.get(name)
        if tool is not None and not tool.unavailable_reason:
            tool.unavailable_reason = reason
            hidden.append(name)
    return hidden


# --------------------------------------------------------------------------
# The Linux engine: llama-server, started and owned by the Linux launcher
# --------------------------------------------------------------------------
#
# Trust on Linux, stated plainly: the macOS check of who answers on the engine's
# port (attributed_transport.CheckedBackend: libproc, csops, lsof, the oMLX.app
# signature) cannot run here. Instead the launcher starts llama-server itself on a
# loopback port it chose, with a fresh per-launch API key in a 0600 file, and hands
# this service the address and the file. The service sends requests only to exactly
# that origin and always with that key, and refuses the local engine outright when
# the key file is missing or readable by anyone else. Another local program of the
# same user could still bind the port first; the launcher aborts if its own child is
# not alive when the port answers, but a kernel-level peer check (SO_PEERCRED on a
# Unix socket) is future work.

ENGINE_URL_ENV = "HARBOR_ENGINE_URL"
ENGINE_KEY_FILE_ENV = "HARBOR_ENGINE_KEY_FILE"
ENGINE_MODEL_ENV = "HARBOR_ENGINE_MODEL"
ENGINE_CONTEXT_ENV = "HARBOR_ENGINE_CONTEXT"

# oMLX, Harbor's own service and the Mac's bundled engine: never the Linux engine.
_RESERVED_PORTS = frozenset({8000, 8765, 8791})
_KEY_FILE_LIMIT = 4096
_KEY = re.compile(r"[\x21-\x7e]{16,512}")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}")


class EngineSettingsError(ValueError):
    """The Linux engine's address, key, model or context is missing or unsafe."""


@dataclass(frozen=True)
class EngineSettings:
    url: str
    key_file: str
    model: str
    context_window: int


def engine_url(environ=None) -> str:
    """HARBOR_ENGINE_URL, exactly `http://127.0.0.1:<port>`; anything else is refused."""
    env = os.environ if environ is None else environ
    raw = env.get(ENGINE_URL_ENV, "")
    if not raw:
        raise EngineSettingsError(f"{ENGINE_URL_ENV} is not set: start Harbor with its launcher")
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError:
        port = None
        parsed = None
    if (parsed is None or parsed.scheme != "http" or parsed.hostname != "127.0.0.1"
            or parsed.netloc != f"127.0.0.1:{port}" or port is None
            or not 1024 <= port <= 65535 or port in _RESERVED_PORTS
            or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
        raise EngineSettingsError(f"{ENGINE_URL_ENV} must be http://127.0.0.1:<port> "
                                  "(a port from 1024 to 65535, not 8000, 8765 or 8791)")
    return f"http://127.0.0.1:{port}"


def engine_model(environ=None) -> str:
    env = os.environ if environ is None else environ
    model = env.get(ENGINE_MODEL_ENV, "") or LINUX_GENERAL_MODEL
    if not _MODEL.fullmatch(model):
        raise EngineSettingsError(f"{ENGINE_MODEL_ENV} is not a valid model id")
    return model


def engine_context(environ=None) -> int:
    env = os.environ if environ is None else environ
    raw = env.get(ENGINE_CONTEXT_ENV, "")
    if not raw:
        return LINUX_DEFAULT_CONTEXT
    if not raw.isascii() or not raw.isdigit() or not 2048 <= int(raw) <= 1_048_576:
        raise EngineSettingsError(f"{ENGINE_CONTEXT_ENV} must be a whole number of tokens "
                                  "from 2048 to 1048576")
    return int(raw)


def engine_key_file(environ=None) -> str:
    env = os.environ if environ is None else environ
    path = env.get(ENGINE_KEY_FILE_ENV, "")
    if not path or not os.path.isabs(path):
        raise EngineSettingsError(f"{ENGINE_KEY_FILE_ENV} is not set to an absolute path: "
                                  "Harbor never talks to an unauthenticated local engine")
    return path


def engine_key(environ=None) -> str:
    """The engine's API key, read from its file now. Refused unless the file is a regular
    file (not a link) owned by this user with no group or other permission bits."""
    path = engine_key_file(environ)
    try:
        # O_NONBLOCK: a FIFO at this path must fail the regular-file check, not hang the open.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                     | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        raise EngineSettingsError(f"The engine key file named by {ENGINE_KEY_FILE_ENV} "
                                  "can't be opened (missing, or a link)") from None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077):
            raise EngineSettingsError(f"The engine key file named by {ENGINE_KEY_FILE_ENV} must be "
                                      "a regular file owned by you with mode 0600")
        if info.st_size > _KEY_FILE_LIMIT:
            raise EngineSettingsError("The engine key file is too large")
        raw = os.read(fd, _KEY_FILE_LIMIT + 1)
    finally:
        os.close(fd)
    try:
        key = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        key = ""
    if not _KEY.fullmatch(key):
        raise EngineSettingsError("The engine key file does not hold one valid key")
    return key


def engine_settings(environ=None) -> EngineSettings:
    """Every Linux engine setting, checked; raises EngineSettingsError with the reason.
    The key file is checked here too, and read again at each use."""
    url = engine_url(environ)
    key_file = engine_key_file(environ)
    engine_key(environ)
    return EngineSettings(url, key_file, engine_model(environ), engine_context(environ))
