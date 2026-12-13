"""The desktop tools as the model sees them on Linux.

`install()` puts Linux functions and wording behind the names the Mac build already has and
adds three tools of its own. It runs only on Linux, so the Mac's registry is untouched.
Receipts start with the same words as the Mac's (router/model_led.py EFFECT_RECEIPTS), and
everything that did not happen is in parentheses.

Nothing above imports service.tools: loading it opens Harbor's databases, and `harbor doctor`
reads this file too.
"""
from __future__ import annotations

import copy
import sys

SETTINGS = {
    "wifi": "Wi-Fi", "bluetooth": "Bluetooth", "do_not_disturb": "Do Not Disturb",
    "dark_mode": "dark mode", "screen_reader": "the screen reader", "mute": "sound off",
}


# -- functions: thin, so a backend is imported only when its tool runs ---------------

def open_app(name: str, target: str | None = None) -> str:
    from service.linux.desktop import apps
    return apps.open_app(name, target)


def quit_app(name: str) -> str:
    from service.linux.desktop import apps
    return apps.quit_app(name)


def list_running_apps() -> str:
    from service.linux.desktop import apps
    return apps.list_running_apps()


def window_control(action: str, app: str = "") -> str:
    from service.linux.desktop import windows
    return windows.control(action, app)


def clipboard_read() -> str:
    from service.linux.desktop import clipboard
    return clipboard.read()


def clipboard_write(text: str) -> str:
    from service.linux.desktop import clipboard
    return clipboard.write(text)


def screen_capture(region: str = "screen", path: str = "") -> str:
    from service.linux.desktop import screen
    return screen.capture(region, path)


def toggle_setting(setting: str, on: bool) -> str:
    from service.linux.desktop import settings
    return settings.toggle(setting, on)


def system_status(section: str = "overview") -> str:
    from service.linux.desktop import status
    return status.system_status(section)


def find_files(query: str, folder: str = "", kind: str = "", content: bool = False,
               limit: int = 15) -> str:
    from service.linux.desktop import files
    return files.find_files(query, folder, kind, content, limit)


def set_level(setting: str, percent: int) -> str:
    from service.linux.desktop import levels
    return levels.set_level(setting, percent)


def media_control(action: str, player: str = "") -> str:
    from service.linux.desktop import media
    return media.media_control(action, player)


def lock_or_sleep(action: str) -> str:
    from service.linux.desktop import power
    return power.lock_or_sleep(action)


# -- wording -------------------------------------------------------------------------

# name -> (function, description, {parameter: description}, aliases or None to keep the Mac's)
_REPLACED = {
    "open_app": (open_app,
        "Open (launch or bring to front) an installed app by name, e.g. 'Firefox', 'Files', "
        "'Spotify'. Optionally open a file or URL with it.", {}, None),
    "quit_app": (quit_app,
        "Quit an app by name. Asks the app to quit, then closes its windows.", {}, None),
    "list_running_apps": (list_running_apps,
        "List the apps open now and, where the desktop says, which one is in front. Use this to "
        "answer 'what do I have open' or before switching to something.", {}, None),
    "window_control": (window_control,
        "Act on the front window: close, minimize, zoom (maximize), enter or exit full screen, or "
        "tile it to the left or right half of the screen.", {}, None),
    "clipboard_read": (clipboard_read, "Read the text on the clipboard.", {}, None),
    "clipboard_write": (clipboard_write,
        "Replace the clipboard's contents with the given text. Requires confirmation.", {}, None),
    "screen_capture": (screen_capture,
        "Take a screenshot and save it to a file. Use `region='window'` for one window, or "
        "'selection' to let the user drag a region. The desktop may ask the user first.",
        {"path": "Where to save it. Defaults to a timestamped file in Pictures."}, None),
    "toggle_setting": (toggle_setting,
        "Turn a setting of this computer on or off: wifi, bluetooth, do_not_disturb, dark_mode, "
        "screen_reader, mute. For a volume or brightness level use set_level.", {},
        ["turn on do not disturb", "stop notifications for a while", "switch bluetooth off",
         "I need to focus, silence everything", "turn wifi off", "get me back on wifi",
         "enable screen reader", "switch to dark mode", "switch to light mode",
         "mute my computer", "unmute the sound"]),
    "system_status": (system_status,
        "Report how this computer is doing (read-only). section='overview' "
        "(default): battery, system version, memory, free disk, CPU load and uptime. section='battery': "
        "charge %, charging state, time remaining, cycle count and battery health. section='network': "
        "local/public IP, Wi-Fi network name, Wi-Fi vs Ethernet, whether the internet works "
        "(read-only; toggle_setting turns Wi-Fi on/off). section='bluetooth': connected devices and "
        "whether Bluetooth is on (read-only). section='focus': whether Do Not Disturb is on "
        "(read-only). section='sound': output volume, mute and microphone volume (read-only). Use it "
        "instead of run_shell.", {},
        ["am I running out of space", "why is my computer so slow",
         "how much storage do I have left", "what's eating my memory",
         "how long has this thing been on", "check my disk space", "what's my ip address",
         "what wifi network am I on", "am I connected to the internet",
         "what's connected over bluetooth", "are my headphones connected",
         "how's my battery health", "how much battery do I have left", "am I plugged in",
         "is do not disturb on", "what's my volume at", "is my computer muted"]),
    "find_files": (find_files,
        "Find files on this computer by NAME or by CONTENT. Use this for ANY 'where is / find / do "
        "I have a file' question, not run_shell with `find`. `query` is what to look for ('lease', "
        "'tax return', 'screenshot'). Set `content=true` to search INSIDE documents rather than just "
        "filenames. Optionally restrict to `folder` (e.g. '~/Downloads') or a file `kind` ('pdf', "
        "'image', 'folder'). Hits come best first (closest name match, then the user's own folders, "
        "then most recently modified), with what was searched.", {}, None),
}

_ADDED = {
    "set_level": (set_level,
        "Set the volume or screen brightness to a percent. For 'a bit louder', read the level with "
        "system_status first.",
        {"type": "object", "properties": {
            "setting": {"type": "string", "enum": ["volume", "brightness"]},
            "percent": {"type": "integer", "minimum": 0, "maximum": 100}},
         "required": ["setting", "percent"]}, "system_write",
        ["turn it up", "turn it down", "set the volume to 40", "make it louder", "quieter please",
         "dim the screen", "make the screen brighter", "brightness to half"]),
    "media_control": (media_control,
        "Play, pause or skip music or video playing on this computer.",
        {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["play", "pause", "next", "previous"]},
            "player": {"type": "string", "description": "Defaults to the one playing."}},
         "required": ["action"]}, "system_write",
        ["pause the music", "play music", "resume the music", "next song", "skip this song",
         "go back a track", "pause spotify", "pause the video"]),
    "lock_or_sleep": (lock_or_sleep,
        "Lock the screen or put the computer to sleep, only when the user asks.",
        {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["lock", "sleep"]}},
         "required": ["action"]}, "system_write",
        ["lock my screen", "lock my computer", "put the computer to sleep", "suspend my laptop"]),
}


# The one-line forms of the descriptions above (service/tools/short_descriptions.py).
_SHORT = {
    "find_files": "Find files by name or content; use instead of shell find.",
    "toggle_setting": "Turn a setting on or off (wifi, dark_mode, mute...); levels use set_level.",
    "system_status": "Read-only status: battery, disk, CPU, Wi-Fi, network, Bluetooth, focus, volume.",
    "list_running_apps": "List open apps and, where known, which is in front.",
    "open_app": "Open or focus an app, optionally with a file or URL.",
    "quit_app": "Quit an app by name.",
    "set_level": "Set the volume or screen brightness to a percent.",
    "media_control": "Play, pause or skip what is playing.",
    "lock_or_sleep": "Lock the screen or sleep the computer, only when the user asks.",
}


def install() -> None:
    """Replace and add the tools above. Safe to call again."""
    from service.tools import registry, short_descriptions
    REGISTRY = registry.REGISTRY
    for name, (func, description, parameters, aliases) in _REPLACED.items():
        tool = REGISTRY[name]
        tool.func, tool.description, tool.retrieval_description = func, description, None
        tool.parameters = copy.deepcopy(tool.parameters)
        for parameter, text in parameters.items():
            tool.parameters["properties"][parameter]["description"] = text
        if aliases is not None:
            tool.aliases = list(aliases)
    REGISTRY["toggle_setting"].parameters["properties"]["setting"]["enum"] = list(SETTINGS)
    for name, (func, description, parameters, category, aliases) in _ADDED.items():
        registry.register(name, description, copy.deepcopy(parameters), category, aliases)(func)
    short_descriptions.SHORT.update(_SHORT)


def narrow(tool_name: str, parameter: str, working: list[str]) -> None:
    """Offer only the choices that work on this computer (an empty list changes nothing: the
    whole tool is hidden then). In `harbor doctor` no tools are loaded, so there is nothing to do."""
    registry = sys.modules.get("service.tools.registry")
    tool = registry.REGISTRY.get(tool_name) if registry else None
    if tool is not None and working:
        tool.parameters["properties"][parameter]["enum"] = list(working)
