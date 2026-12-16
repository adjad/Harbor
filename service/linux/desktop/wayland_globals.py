"""Which protocols a Wayland compositor offers, asked over its socket.

Only the few messages needed to list the registry are spoken: wl_display.get_registry, then
wl_display.sync, and every wl_registry.global event up to the sync's answer. Each message is
a header (object id, then size << 16 | opcode, in host byte order) and padded arguments.
"""
from __future__ import annotations

import os
import socket
import struct
import sys
import time

_TIMEOUT = 1.0
_MAX_BYTES = 256 * 1024         # a registry is a few kilobytes; more is not a compositor's
_MAX_MESSAGE = 4096
_ORDER = sys.byteorder == "little" and "<" or ">"
_DISPLAY, _REGISTRY, _CALLBACK = 1, 2, 3     # object ids: the display is always 1


def _socket_path(environ) -> str:
    name = environ.get("WAYLAND_DISPLAY", "")
    if not name:
        return ""
    if os.path.isabs(name):
        return name
    runtime = environ.get("XDG_RUNTIME_DIR", "")
    return os.path.join(runtime, name) if runtime else ""


def _request(object_id: int, opcode: int, new_id: int) -> bytes:
    return struct.pack(f"{_ORDER}III", object_id, (12 << 16) | opcode, new_id)


def _string(body: bytes, at: int) -> tuple[str, int] | None:
    """The padded string at `at` and where the next argument starts."""
    if at + 4 > len(body):
        return None
    (size,) = struct.unpack_from(f"{_ORDER}I", body, at)
    end = at + 4 + size
    if size < 1 or end > len(body) or body[end - 1] != 0:
        return None
    return body[at + 4:end - 1].decode("utf-8", "replace"), at + 4 + (size + 3) // 4 * 4


def names(environ=None) -> frozenset[str]:
    """The compositor's global interface names, or an empty set when it can't be asked."""
    path = _socket_path(os.environ if environ is None else environ)
    if not path:
        return frozenset()
    found: set[str] = set()
    received = 0
    pending = b""
    deadline = time.monotonic() + _TIMEOUT
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(_TIMEOUT)
            sock.connect(path)
            sock.sendall(_request(_DISPLAY, 1, _REGISTRY) + _request(_DISPLAY, 0, _CALLBACK))
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    return frozenset()
                sock.settimeout(left)
                chunk = sock.recv(4096)
                received += len(chunk)
                if not chunk or received > _MAX_BYTES:
                    return frozenset()
                pending += chunk
                while len(pending) >= 8:
                    target, word = struct.unpack_from(f"{_ORDER}II", pending)
                    size, opcode = word >> 16, word & 0xFFFF
                    if size < 8 or size > _MAX_MESSAGE or size % 4:
                        return frozenset()
                    if len(pending) < size:
                        break
                    body, pending = pending[8:size], pending[size:]
                    if target == _DISPLAY and opcode == 0:      # wl_display.error
                        return frozenset()
                    if target == _CALLBACK and opcode == 0:     # wl_callback.done
                        return frozenset(found)
                    if target == _REGISTRY and opcode == 0:     # wl_registry.global
                        text = _string(body, 4)
                        if text is not None:
                            found.add(text[0][:128])
    except (OSError, struct.error):
        return frozenset()
