"""The "Harbor on your phone" entry in Settings and first-run setup on Linux
(service/setup/connections.py), over linux_setup.py.

The QR code holds the phone's secret. It goes to the screen that asked, once, and nowhere else.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from . import linux_setup, qr

KIND = "harbor_phone"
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
    detail = "Scan this with Harbor on your phone."
    if not made["service_ok"]:
        detail += " " + made["service"]
    return Result(state="pair", detail=detail, qr=picture, expires_in=made["expires_in"])


async def remove(account_id: str) -> None:
    await asyncio.to_thread(linux_setup.revoke, account_id)


def register() -> None:
    from service.setup import connections
    connections.register(connections.Kind(
        id=KIND, title="Harbor on your phone", order=75, connect="pair", action="Pair a phone", many=True,
        detail="Use Harbor from your phone, over your own Tailscale network. This computer has to be on.",
        fields=(connections.Field(id="name", label="Name for this phone", default="My phone"),),
        accounts=accounts, start=start, remove=remove, help_url="https://tailscale.com/download"))
