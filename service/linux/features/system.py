"""Apps, windows, settings, levels, media, power and the clipboard on this machine."""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)
AREA = "system"

_BROKEN = "Harbor couldn't check whether this works on this computer. `harbor doctor` shows why."


def _ask(function, names: tuple[str, ...]) -> dict[str, str]:
    """{name: reason} from one probe. A probe that fails hides its tools, never the service."""
    try:
        found = function()
        return {name: found.get(name, _BROKEN) for name in names}
    except Exception:  # noqa: BLE001 - interface 1: tools() never raises
        log.exception("a desktop probe failed")
        return {name: _BROKEN for name in names}


def _windows() -> dict[str, str]:
    from service.linux.desktop import windows
    return {"window_control": windows.reason()}


def _apps() -> dict[str, str]:
    from service.linux.desktop import apps
    return apps.available()


def _clipboard() -> dict[str, str]:
    from service.linux.desktop import clipboard
    return clipboard.available()


def settings_state() -> dict[str, str]:
    from service.linux.desktop import settings
    from service.linux.desktop.tools import SETTINGS
    return _ask(settings.available, tuple(SETTINGS))


def levels_state() -> dict[str, str]:
    from service.linux.desktop import levels
    return _ask(levels.available, ("volume", "brightness"))


def power_state() -> dict[str, str]:
    from service.linux.desktop import power
    return _ask(power.available, ("lock", "sleep"))


def _media() -> dict[str, str]:
    from service.linux.desktop import media
    return {"media_control": media.available()}


def _choices(tool: str, parameter: str, state: dict[str, str]) -> str:
    """Offer the choices that work; with none, the reason the first one doesn't."""
    from service.linux.desktop import tools as desktop_tools
    working = [name for name, reason in state.items() if not reason]
    desktop_tools.narrow(tool, parameter, working)
    return "" if working else next(iter(state.values()))


def tools() -> dict[str, str]:
    return {
        **_ask(_apps, ("open_app", "quit_app", "list_running_apps")),
        **_ask(_windows, ("window_control",)),
        **_ask(_clipboard, ("clipboard_read", "clipboard_write")),
        **_ask(_media, ("media_control",)),
        "toggle_setting": _choices("toggle_setting", "setting", settings_state()),
        "set_level": _choices("set_level", "setting", levels_state()),
        "lock_or_sleep": _choices("lock_or_sleep", "action", power_state()),
        "system_status": "",
    }


_TITLES = {"open_app": "Opening apps", "quit_app": "Quitting apps",
           "list_running_apps": "Listing open apps", "window_control": "Moving windows",
           "clipboard_read": "Reading the clipboard", "clipboard_write": "Copying to the clipboard",
           "media_control": "Media keys"}


def doctor() -> list[tuple[str, str, str]]:
    from service.linux.desktop.tools import SETTINGS
    states = tools()
    rows = [(title, states[name]) for name, title in _TITLES.items()]
    rows += [(SETTINGS[k][0].upper() + SETTINGS[k][1:], v) for k, v in settings_state().items()]
    rows += [(k.capitalize(), v) for k, v in {**levels_state(), **power_state()}.items()]
    return [(title, "missing" if reason else "ok", reason or "Works on this desktop.")
            for title, reason in rows]
