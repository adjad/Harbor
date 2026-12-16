"""`harbor ctl`: tells the running Harbor what to do, from a desktop's own shortcut or a script."""
from __future__ import annotations

import subprocess
import sys

APP_ID = "com.harbor.assistant"
PATH = "/com/harbor/assistant"
COMMANDS = {"ask": "open the card on Ask, or close it", "voice": "ask by voice", "look": "ask about the screen",
            "search": "search", "toggle": "open the card, or close it", "open": "open the card",
            "quit": "quit Harbor"}


def send(command: str, start: list[str]) -> int:
    """`start` is the command that runs Harbor, used when it is not running yet."""
    from gi.repository import Gio, GLib

    if command not in COMMANDS:
        raise ValueError(command)
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        running = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                "NameHasOwner", GLib.Variant("(s)", (APP_ID,)), None, Gio.DBusCallFlags.NONE,
                                2000, None).unpack()[0]
        if running:
            bus.call_sync(APP_ID, PATH, "org.freedesktop.Application", "ActivateAction",
                          GLib.Variant("(sava{sv})", (command, [], {})), None, Gio.DBusCallFlags.NONE, 5000, None)
            return 0
    except GLib.Error as error:
        print(f"Harbor could not be reached: {error.message}", file=sys.stderr)
        return 1
    if command == "quit":
        return 0
    # Opening is what every other command is for. It answers once its service has started.
    try:
        subprocess.Popen(start, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError as error:
        print(f"Harbor could not be started: {error.strerror}", file=sys.stderr)
        return 1
    return 0
