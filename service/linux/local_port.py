"""What the service listens on besides the card's socket: closed unless the person needs it.

"developer" (the setting) opens 127.0.0.1's port. Any program of any account on this
computer can connect to it, so it is off by default. "phone" (pairing one; the phone feature
calls set_wanted) opens the phone gateway's own Unix socket instead (service/linux/phone_socket.py),
which only this person's programs can reach. Both still need the app key, or the gateway's
own key on the few routes it forwards (service/local_http.AppKeyGuard), and neither ever serves
what only the card may ask for (peers.is_shell).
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
NO_PHONE = "Harbor can't reach a phone in this session."
NO_PHONE_HERE = "Only your own Harbor can reach a phone, not one with another data folder."


class Listener(Protocol):
    """What the entry point offers (service/linux/serve.py)."""
    def port_open(self) -> int | None: ...
    async def open_port(self, port: int) -> None: ...
    async def close_port(self) -> None: ...
    def phone_open(self) -> bool: ...
    async def open_phone(self) -> None: ...         # OSError with a sentence when it can't
    async def close_phone(self) -> None: ...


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
    """"listening": the port is open; "phone_socket": the phone's socket is."""
    return {**wanted(), "port": port_number(), "listening": bool(_listener and _listener.port_open()),
            "phone_socket": bool(_listener and _listener.phone_open()), "problem": _problem}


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
    want = wanted()
    if _listener is None:
        _problem = " ".join(filter(None, (NOT_AVAILABLE if want["developer"] else "",
                                          NO_PHONE if want["phone"] else "")))
        return
    _problem = " ".join(filter(None, (await _apply_port(want["developer"]), await _apply_phone(want["phone"]))))


async def _apply_port(want: bool) -> str:
    if not want:
        await _listener.close_port()
        return ""
    port = port_number()
    if port is None:
        return NOT_AVAILABLE
    try:
        await _listener.open_port(port)
    except OSError as error:
        return TAKEN.format(port=port) if error.errno == errno.EADDRINUSE else NOT_AVAILABLE
    return ""


async def _apply_phone(want: bool) -> str:
    from service.identity import is_sandbox
    if not want:
        await _listener.close_phone()
        return ""
    if is_sandbox():                    # the socket's place is per person, not per data folder
        await _listener.close_phone()
        return NO_PHONE_HERE
    try:
        await _listener.open_phone()
    except OSError as error:
        said = error.args[0] if len(error.args) == 1 and isinstance(error.args[0], str) else ""
        return said if said.endswith(".") or "chmod" in said else NO_PHONE
    return ""


async def set_wanted(reason: str, on: bool) -> dict:
    """Save the choice, then open or close the port or the phone's socket to match, before
    returning. Returns status()."""
    if reason not in REASONS:
        raise ValueError(reason)
    from service.paths import private_write_bytes
    async with _guard():
        private_write_bytes(_file(), json.dumps({**wanted(), reason: bool(on)}).encode())
        await _apply()
    return status()
