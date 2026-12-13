"""The "Harbor on your phone" entry in Settings and first-run setup on Linux
(service/setup/connections.py), over linux_setup.py.

The QR code holds the phone's secret. It goes to the screen that asked, once, and nowhere else.
"""
from __future__ import annotations

import asyncio
import importlib.util
import logging
import time
from typing import Any

from . import backend, linux_setup, qr

KIND = "harbor_phone"
_PORT_LOOK_S = 2.0        # two small files read: a phone removed in a terminal closes the socket at once
log = logging.getLogger(__name__)
_DAY = 86400


def accounts() -> list[Any]:
    """The paired phones, from Harbor's own files. Runs nothing."""
    from service.setup.connections import Account
    return [Account(id=phone["id"], label=phone["name"] or "Phone",
                    state="working" if phone["waiting"] else "reconnect" if phone["unused_90_days"] else "ok",
                    detail="Waiting for the phone to scan the code." if phone["waiting"] else _seen(phone["last_seen"]))
            for phone in linux_setup.saved_devices()]


def _seen(at: float | None) -> str:
    if not at:
        return "Not used yet."
    days = int((time.time() - at) // _DAY)
    return "Used today." if days < 1 else "Last used yesterday." if days == 1 else f"Last used {days} days ago."


def paired_now() -> bool:
    """Whether a phone is paired, leaving out one whose code ran out with no phone scanning it
    (the sweep that removes it may not have run yet). Runs nothing."""
    pending, now = linux_setup._read_pending(), linux_setup._wall()
    return any(not (phone.get("waiting") and pending.get(phone["id"], now + 1) <= now)
               for phone in linux_setup.saved_devices())


async def keep_port() -> None:
    """The gateway reaches the service on the phone's own Unix socket
    (service/linux/phone_socket.py), which the service opens only while a phone is paired:
    local_port.set_wanted("phone") opens that socket, never a port."""
    if importlib.util.find_spec("service.linux.local_port") is None:
        return
    from service.linux import local_port
    paired = await asyncio.to_thread(paired_now)
    await local_port.set_wanted("phone", paired and not backend.linux_problem())


async def watch_port() -> None:
    """keep_port whenever the answer changes by itself: a code that ran out with no phone, or
    a phone paired or removed in a terminal (another program, so Harbor can only look; it
    looks every _PORT_LOOK_S). Harbor asks at start too, so a phone paired before it started
    has its socket."""
    before = None
    while True:
        try:
            now = await asyncio.to_thread(paired_now)
            if now != before:
                await keep_port()
                before = now
        except Exception as error:  # noqa: BLE001 - try again at the next look
            log.warning("the phone's port could not be checked (%s)", type(error).__name__)
        await asyncio.sleep(_PORT_LOOK_S)


async def start(values: dict[str, str], account_id: str | None = None) -> Any:
    from service.setup.connections import Result
    try:
        # Drawn first with a stand-in: a code that can't be shown must not leave a phone paired.
        if await asyncio.to_thread(qr.matrix_text, "harbor") is None:
            return Result(state="retry", detail=qr.unavailable_reason())
        made = await asyncio.to_thread(linux_setup.start_pairing, values["name"])
    except linux_setup.SetupError as error:
        return Result(state="retry", detail=str(error))
    picture = await asyncio.to_thread(qr.matrix_text, made["url"])
    if picture is None:
        await asyncio.to_thread(linux_setup.revoke, made["device_id"])
        return Result(state="retry", detail=qr.unavailable_reason())
    if account_id is not None:              # only now does the new code replace the old pairing
        await asyncio.to_thread(linux_setup.revoke, account_id)
    await keep_port()
    detail = "Scan this with Harbor on your phone."
    if not made["service_ok"]:
        detail += " " + made["service"]
    return Result(state="pair", detail=detail, qr=picture, expires_in=made["expires_in"])


async def remove(account_id: str) -> None:
    try:
        await asyncio.to_thread(linux_setup.revoke, account_id)
    finally:
        await keep_port()


def register() -> None:
    if backend.linux_problem():         # Settings offers no phone link that can't run
        return
    from service.setup import connections
    connections.register(connections.Kind(
        id=KIND, title="Harbor on your phone", order=75, connect="pair", action="Pair a phone", many=True,
        detail="Use Harbor from your phone, over your own Tailscale network. This computer has to be on.",
        fields=(connections.Field(id="name", label="Name for this phone", default="My phone"),),
        accounts=accounts, start=start, remove=remove, help_url="https://tailscale.com/download"))
