"""Linux: searching the person's browser history (service/browser/history_reader.py), and the
link to Harbor's browser extension (service/browser/link).

Both are off until the person turns them on, and the tools say so until then.
"""
from __future__ import annotations

import importlib
import importlib.util
import logging

AREA = "browser"
TOOLS = {"search_browser_history": (), "read_browser_page": (), "browser_action": ()}

log = logging.getLogger(__name__)

_OFF = "Browser history is turned off; turn it on in Harbor's Settings, under Privacy, to use it."


_NOT_PAIRED = "No browser is connected to Harbor. Connect one in Harbor's Settings to use this."


def _reader():
    from service.browser import history_reader
    return history_reader


def tools() -> dict[str, str]:
    from service.browser.link.listener import LINK
    from service.browser.link import turn
    link = turn.NOT_IN_BUILD if not turn.available() else "" if LINK.known else _NOT_PAIRED
    return {"search_browser_history": "" if _reader().is_enabled() else _OFF,
            "read_browser_page": link, "browser_action": link}


def doctor() -> list[tuple[str, str, str]]:
    return [*_history(), _link()]


def _link() -> tuple[str, str, str]:
    from service.browser.link.listener import LINK
    from service.browser.link import turn
    if not turn.available():
        from service.browser.link import pairings
        left = " A browser connected earlier can be removed in Harbor's Settings." if pairings.held() else ""
        return ("Browser link", "ok", f"{turn.NOT_IN_BUILD} No port is open for one.{left}")
    if not LINK.known:
        return ("Browser link", "ok", "No browser is connected, and no port is open for one.")
    if LINK.port is None:
        return ("Browser link", "missing", "Other programs are using the ports the browser link needs.")
    if not LINK.sessions:
        return ("Browser link", "limited", "Harbor is waiting for the connected browser to open.")
    return ("Browser link", "ok", "Harbor can read pages on the sites allowed in the extension.")


def _history() -> list[tuple[str, str, str]]:
    reader = _reader()
    if not reader.is_enabled():
        return [("Browser history", "ok", "Browser history is turned off. Turn it on in Harbor's Settings.")]
    names = [item["name"] for item in reader.status()["browsers"] if item["read"]]
    if names:
        return [("Browser history", "ok", "Harbor is reading history from " + ", ".join(names) + ".")]
    return [("Browser history", "limited",
             "Browser history is on, but Harbor has not read any browser yet.")]


def _moved() -> None:
    importlib.import_module("service.linux.capabilities").changed(AREA)


def start(app) -> None:
    importlib.import_module("service.linux.capabilities").background(
        _reader().run_forever(), "browser-history")
    from service.browser.link.listener import LINK
    from service.browser.link import turn
    if turn.available():
        LINK.on_change = _moved
        importlib.import_module("service.linux.capabilities").background(_run_link(LINK), "browser-link")
    if importlib.util.find_spec("service.setup.connections") is not None:     # the Settings screens' part
        from service.browser.link import setup
        setup.register()


async def _run_link(link) -> None:
    """The port is open only while a browser is paired, or being paired."""
    import asyncio
    try:
        await link.start()
        await asyncio.Event().wait()
    finally:
        await link.stop()


def routers() -> list:
    """History's route, and the link's own only in a build that has the link."""
    from service.browser import history_api
    from service.browser.link import turn
    if not turn.available():
        return [history_api.router]
    from service.browser.link import canvas
    return [history_api.router, canvas.router]


def _install() -> None:
    """Register the link's tools only in a build that has the link. Off, they don't exist:
    no model sees them and nothing can call them."""
    from service.browser.link import turn
    if not turn.available():
        return
    from service.browser.link import tools as link_tools
    link_tools.install()


_install()
_reader().add_listener(_moved)
