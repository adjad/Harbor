"""Connecting a browser, for the one screen that draws every account (service/setup)."""
from __future__ import annotations

import asyncio
from typing import Any

from service.browser.link import pairings, turn
from service.browser.link.listener import LINK

KIND = "browser"
HOW = ("Add the Harbor extension to your browser, choose its button, and type this code there. "
       "Harbor can then read only the sites you allow in the extension.")


OFF = "Harbor can't use your browser in this version. You can remove it here."


def shown() -> str:
    """"" when Settings has something to show: the link, or a browser left from a version with it."""
    return "" if turn.available() or pairings.held() else turn.NOT_IN_BUILD


def accounts() -> list[Any]:
    from service.setup.connections import Account
    if not turn.available():
        return [Account(p.id, p.name, "error", OFF) for p in pairings.held()]

    def state(p: pairings.Pairing) -> tuple[str, str]:
        if p.id in LINK.sessions:
            return "ok", "Connected."
        return ("locked", LINK.no_keys) if LINK.no_keys else ("ok", "This browser isn't open now.")
    return [Account(p.id, p.name, *state(p)) for p in pairings.listed()]


async def start(values: dict[str, str], account_id: str | None = None) -> Any:
    from service.linux import secrets
    from service.setup.connections import Result
    if not turn.available():
        return Result(state="retry", detail=turn.NOT_IN_BUILD)
    # Before a code is shown: pairing is refused when there is nowhere safe for its key.
    state = await asyncio.to_thread(secrets.status)
    if state["state"] != "ready":
        return Result(state="retry", detail=state["detail"])
    if len(await asyncio.to_thread(pairings.listed)) >= pairings.MAX:
        return Result(state="retry", detail="Too many browsers are connected. Remove one first.")
    try:
        code, seconds = await LINK.show_code()
    except OSError:
        return Result(state="retry", detail="Other programs are using the ports the browser link needs.")
    return Result(state="pair", detail=HOW, code="-".join((code[:4], code[4:8], code[8:])), expires_in=seconds)


async def remove(account_id: str) -> None:
    await LINK.remove(account_id)


def register() -> None:
    from service.setup import connections
    connections.register(connections.Kind(
        id=KIND, title="Browser", detail="Read pages you ask about and act on them, with a card every time.",
        order=80, connect="pair", accounts=accounts, start=start, remove=remove, available=shown, many=True))
