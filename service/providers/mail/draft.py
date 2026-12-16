"""A draft on Linux: a filled-in compose window in the person's own mail app, through the
desktop's Email portal. Harbor sends nothing and keeps nothing; the person reads it, changes
it and sends it there, or closes it.

The portal is the only way used. `xdg-open` and `xdg-email` would put the whole message on a
command line, where other programs on this computer can read it.
"""
from __future__ import annotations

import asyncio
import importlib.util
from urllib.parse import quote

KIND = "draft_email"
INTERFACE = "org.freedesktop.portal.Email"
WAIT_S = 20.0                 # for the window, or for the person to choose a mail app
PROBE_AGAIN_S = 60.0
# The portal hands the mail app one mailto: address, and Linux allows 128 KiB for it.
_MAX_MAILTO = 100_000

_NO_WINDOW = "Your desktop couldn't open a new email. Choose a default mail app in your desktop's settings"
_TOO_LONG = "The message is too long to hand to your mail app"
_OLD_PORTAL = "This desktop can open a new email to one person only, with nobody in Cc"


def _no(error: str) -> dict:
    return {"ok": False, "error": error}


def _version() -> int:
    """The desktop's version of the Email portal; 0 when it has none. Blocking."""
    try:
        from service.linux import bus
    except ImportError:
        return 0
    return bus.portal_version(INTERFACE)


def compose(payload: dict) -> dict:
    """Open the window. Blocking: runs on a worker thread."""
    from service.linux import bus
    to = [str(a) for a in payload.get("to") or []]
    cc = [str(a) for a in payload.get("cc") or []]
    subject, body = str(payload.get("subject") or ""), str(payload.get("body") or "")
    if not to:
        return _no("There is nobody to write to")
    if any(not a.isprintable() or " " in a or a.count("@") != 1 for a in (*to, *cc)):
        return _no("One of the addresses isn't an email address")
    if "\0" in subject + body or len(quote("".join((*to, *cc, subject, body)))) > _MAX_MAILTO:
        return _no(_TOO_LONG)
    options = {"subject": ("s", " ".join(subject.split())), "body": ("s", body)}
    if len(to) == 1 and not cc:
        options["address"] = ("s", to[0])        # every version of the portal knows this one
    elif _version() >= 3:
        options["addresses"] = ("as", to)
        if cc:
            options["cc"] = ("as", cc)
    else:
        return _no(_OLD_PORTAL)                  # it would open the window with people left out
    try:
        with bus.connect() as session:
            response, _results = session.portal(INTERFACE, "ComposeEmail", "s", ("",), options, WAIT_S)
    except TimeoutError:
        return _no("The new email didn't open in time")
    except bus.BusError:                         # its text can quote what was sent
        return _no(_NO_WINDOW)
    if response == 1:
        return _no("The new email was closed before it opened")
    return {"ok": True} if response == 0 else _no(_NO_WINDOW)


async def offer() -> None:
    """Offer drafts once this desktop can open one. It may start after the service does."""
    if importlib.util.find_spec("service.linux.bus") is None:
        return                                   # this build has no way to ask the desktop
    while not await asyncio.to_thread(_version):
        await asyncio.sleep(PROBE_AGAIN_S)
    from service.linux import executors
    executors.register(KIND, compose)
