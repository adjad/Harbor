"""Linux: searching the person's browser history (service/browser/history_reader.py).

It is off until the person turns it on, and the tool says so until then.
"""
from __future__ import annotations

import importlib
import logging

AREA = "browser"
TOOLS = {"search_browser_history": ()}

log = logging.getLogger(__name__)

_OFF = "Browser history is turned off; turn it on in Harbor's Settings, under Privacy, to use it."


def _reader():
    from service.browser import history_reader
    return history_reader


def tools() -> dict[str, str]:
    return {"search_browser_history": "" if _reader().is_enabled() else _OFF}


def doctor() -> list[tuple[str, str, str]]:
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


def routers() -> list:
    from service.browser import history_api
    return [history_api.router]


_reader().add_listener(_moved)
