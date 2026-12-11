"""The service's port on 127.0.0.1: closed unless the person needs it.

Harbor's card uses the Unix socket. The port is for the phone gateway, a separate program
that can't use that socket, and for developers. Any program of any account on this computer
can connect to it, so it is off by default. Everything it serves still needs the app key,
or the gateway's own key on the few routes it forwards (service/local_http.AppKeyGuard), and
it never serves what only the card may ask for (peers.is_shell).

Two reasons may each want it open: "developer" (the setting) and "phone" (pairing one; the
phone feature calls set_wanted). It closes when neither does.
"""
from __future__ import annotations

import asyncio
import errno
import json
import os
from typing import Protocol

REASONS = ("developer", "phone")
PRODUCTION_PORT = 8765
# Another data folder's service must not sit where the real Harbor listens. It names its own.
PORT_ENV = "HARBOR_LOCAL_PORT"
_RESERVED = frozenset({8000, 8765, 8791})

NOT_AVAILABLE = "Harbor can't open its local port in this session."
TAKEN = "Another program is using port {port}, so Harbor can't open it."


class Listener(Protocol):
    """What the entry point offers (service/linux/serve.py)."""
    def port_open(self) -> int | None: ...
    async def open_port(self, port: int) -> None: ...
    async def close_port(self) -> None: ...


_listener: Listener | None = None
_problem = ""
_lock: asyncio.Lock | None = None


def _file():
    from service.paths import moe_dir
    return moe_dir() / "linux-local-port.json"


def wanted() -> dict[str, bool]:
    """Anything unreadable is off: a damaged file never opens the port."""
    try:
        with open(_file(), "rb") as source:
            doc = json.loads(source.read(4096))
    except (OSError, ValueError):
        doc = None
    doc = doc if isinstance(doc, dict) else {}
    return {reason: doc.get(reason) is True for reason in REASONS}


def port_number() -> int | None:
    """8765 for the person's own Harbor; for another data folder, the port it names, or None."""
    from service.identity import is_sandbox
    if not is_sandbox():
        return PRODUCTION_PORT
    raw = os.environ.get(PORT_ENV, "")
    port = int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 5 else 0
    return port if 1024 <= port <= 65535 and port not in _RESERVED else None


def status() -> dict:
    return {**wanted(), "port": port_number(), "listening": bool(_listener and _listener.port_open()),
            "problem": _problem}


def _guard() -> asyncio.Lock:
    global _lock
    if _lock is None:
        _lock = asyncio.Lock()
    return _lock


async def bind(listener: Listener | None) -> None:
    """The entry point hands over its listener once it serves; None forgets it."""
    global _listener, _lock
    _listener, _lock = listener, None
    if listener is not None:
        async with _guard():
            await _apply()


async def _apply() -> None:
    global _problem
    _problem = ""
    want = any(wanted().values())
    if _listener is None:
        _problem = NOT_AVAILABLE if want else ""
        return
    if not want:
        await _listener.close_port()
        return
    port = port_number()
    if port is None:
        _problem = NOT_AVAILABLE
        return
    try:
        await _listener.open_port(port)
    except OSError as error:
        _problem = TAKEN.format(port=port) if error.errno == errno.EADDRINUSE else NOT_AVAILABLE


async def set_wanted(reason: str, on: bool) -> dict:
    """Save the choice, then open or close the port to match. Returns status()."""
    if reason not in REASONS:
        raise ValueError(reason)
    from service.paths import private_write_bytes
    async with _guard():
        private_write_bytes(_file(), json.dumps({**wanted(), reason: bool(on)}).encode())
        await _apply()
    return status()
