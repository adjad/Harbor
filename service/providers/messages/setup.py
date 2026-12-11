"""The "Android phone" entry in Settings and first-run setup (service/setup/connections.py).

Harbor does not pair anything itself: the person pairs the phone in KDE Connect, where they
compare its key, and then connects that phone here. Only this step turns texts on.
"""
from __future__ import annotations

import asyncio
from typing import Any

from service.providers.messages import source
from service.providers.messages.kdeconnect import MISSING, WHY, Unavailable

KIND = "phone"
HOW = ("Install KDE Connect on this computer and on your Android phone, put both on the same network, "
       "and pair them in KDE Connect. Then choose Connect.")
_STATE = {"ok": "ok", "working": "working"}


def accounts() -> list[Any]:
    from service.setup.connections import Account
    phone = source.chosen()
    if phone is None:
        return []
    kind, detail = source.SOURCE.state
    if kind == "not_paired":
        state = "reconnect"
    else:
        state = _STATE.get(kind, "error")
    return [Account(id=phone["device"], label=phone["name"], state=state, detail=detail)]


async def start(values: dict[str, str], account_id: str | None = None) -> Any:
    """Connect the phone that is paired with KDE Connect now."""
    from service.setup.connections import Result
    try:
        phones = await asyncio.to_thread(source.SOURCE.link.phones)
    except Unavailable as why:
        return Result(state="retry", detail=HOW if why.kind == MISSING else str(why))
    except Exception:  # noqa: BLE001 - no session bus, or KDE Connect not answering
        return Result(state="retry", detail=WHY[MISSING])
    if account_id is not None:
        phones = [p for p in phones if p.id == account_id]
    if not phones:
        return Result(state="retry", detail=HOW)
    near = [p for p in phones if p.reachable]
    if len(near) > 1:
        return Result(state="retry", detail="More than one phone is paired and in reach. Leave only the one you "
                                            "want on this network, then choose Connect.")
    if not near:
        return Result(state="retry", detail=WHY["phone_offline"])
    phone = near[0]
    try:
        await asyncio.to_thread(source.SOURCE.link.check, phone.id)
    except Unavailable as why:
        return Result(state="retry", detail=str(why))
    old = source.chosen()
    if old is not None and old["device"] != phone.id:
        await source.SOURCE.disconnect()
    await asyncio.to_thread(source.choose, phone.id, phone.name)
    source.SOURCE.start()
    return Result(state="ok", detail=f"Harbor can now read and send texts through {phone.name}. "
                                     "It asks you before it sends one.")


async def remove(_account_id: str) -> None:
    await source.SOURCE.disconnect()


def register() -> None:
    from service.setup import connections
    connections.register(connections.Kind(
        id=KIND, title="Android phone", order=70, connect="pair", action="Connect",
        detail="Read and send texts through your phone with KDE Connect. iPhones can't do this.",
        accounts=accounts, start=start, remove=remove, help_url="https://kdeconnect.kde.org/"))
