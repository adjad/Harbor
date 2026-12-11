"""Turning Wi-Fi, Bluetooth, dark mode, Do Not Disturb, the screen reader and mute on or off.

Each change is read back. What the desktop did not confirm is said as "asked", not "done".
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from service.linux import bus
from service.linux.bus import BusError
from service.linux.desktop import levels, proc
from service.linux.desktop import session as sessions

_NAMES = {"wifi": "Wi-Fi", "bluetooth": "Bluetooth", "do_not_disturb": "Do Not Disturb",
          "dark_mode": "dark mode", "screen_reader": "the screen reader", "mute": "mute"}

NM = "org.freedesktop.NetworkManager"
NM_PATH = "/org/freedesktop/NetworkManager"
IWD = "net.connman.iwd"
BLUEZ = "org.bluez"
OBJECTS = "org.freedesktop.DBus.ObjectManager"
NOTIFICATIONS = "org.freedesktop.Notifications"
INTERFACE_SCHEMA = "org.gnome.desktop.interface"
NOTIFY_SCHEMA = "org.gnome.desktop.notifications"
A11Y_SCHEMA = "org.gnome.desktop.a11y.applications"


def _settle(read, want):
    return levels.settle(read, lambda got: got == want)


def _outcome(key: str, on: bool, got, note: str = "") -> str:
    label, word = _NAMES[key], "on" if on else "off"
    if got is on:
        return f"{label[:1].upper()}{label[1:]} turned {word}.{note}"
    if got is None:
        return f"(I asked for {label} to be turned {word}, but I couldn't check that it changed.)"
    return f"(I asked for {label} to be turned {word}, but it still looks {'on' if got else 'off'}.)"


def _refused(key: str, exc: BusError) -> str:
    return f"(The computer didn't let Harbor change {_NAMES[key]}: {exc.message.rstrip('.')}.)"


def _gsettings_has(schema: str, key: str) -> bool:
    if not proc.which("gsettings"):
        return False
    done = proc.run(["gsettings", "list-keys", schema], timeout=3.0)
    return done.ok and key in done.out.split()


def _gsettings_get(schema: str, key: str) -> str | None:
    done = proc.run(["gsettings", "get", schema, key], timeout=3.0)
    return done.out.strip().strip("'") if done.ok else None


# -- Wi-Fi ----------------------------------------------------------------------------

def _wifi_reason() -> str:
    try:
        with bus.connect("system") as system:
            if system.has(NM) or system.has(IWD):
                return ""
    except BusError:
        pass
    return "Harbor needs NetworkManager or iwd to turn Wi-Fi on or off here."


def _wifi_nm(system, on: bool) -> str:
    if not system.get(NM, NM_PATH, NM, "WirelessHardwareEnabled"):
        return "(The Wi-Fi switch on this computer is off. Turn it on with the switch or key first.)"
    devices = system.call(NM, NM_PATH, NM, "GetDevices")[0]
    types = []
    for path in devices:
        try:
            types.append(system.get(NM, path, NM + ".Device", "DeviceType"))
        except BusError:
            pass
    if 2 not in types:                       # NM_DEVICE_TYPE_WIFI
        return "(There is no Wi-Fi in this computer.)"
    system.set(NM, NM_PATH, NM, "WirelessEnabled", "b", on)
    return _outcome("wifi", on, _settle(lambda: system.get(NM, NM_PATH, NM, "WirelessEnabled"), on))


def _wifi_iwd(system, on: bool) -> str:
    objects = system.call(IWD, "/", OBJECTS, "GetManagedObjects")[0]
    radios = [path for path, found in objects.items() if IWD + ".Device" in found]
    if not radios:
        return "(There is no Wi-Fi in this computer.)"
    for path in radios:
        system.set(IWD, path, IWD + ".Device", "Powered", "b", on)

    def read():
        states = {system.get(IWD, path, IWD + ".Device", "Powered") for path in radios}
        return states.pop() if len(states) == 1 else (not on)
    return _outcome("wifi", on, _settle(read, on))


def _wifi(on: bool) -> str:
    with bus.connect("system") as system:
        return _wifi_nm(system, on) if system.has(NM) else _wifi_iwd(system, on)


# -- Bluetooth ------------------------------------------------------------------------

def _bluetooth_reason() -> str:
    try:
        with bus.connect("system") as system:
            if system.has(BLUEZ, activatable=True):
                return ""
    except BusError:
        pass
    return "Harbor needs BlueZ (the bluez package) to turn Bluetooth on or off."


def _bluetooth(on: bool) -> str:
    with bus.connect("system") as system:
        objects = system.call(BLUEZ, "/", OBJECTS, "GetManagedObjects")[0]
        adapters = [path for path, found in objects.items() if BLUEZ + ".Adapter1" in found]
        if not adapters:
            return "(There is no Bluetooth in this computer.)"
        for path in adapters:
            try:
                system.set(BLUEZ, path, BLUEZ + ".Adapter1", "Powered", "b", on)
            except BusError as exc:
                if "rfkill" in exc.message.lower() or "blocked" in exc.message.lower():
                    return ("(Bluetooth is switched off with a switch or key on this computer. "
                            "Turn that on first.)")
                raise

        def read():
            states = {system.get(BLUEZ, path, BLUEZ + ".Adapter1", "Powered") for path in adapters}
            return states.pop() if len(states) == 1 else (not on)
        return _outcome("bluetooth", on, _settle(read, on))


# -- dark mode ------------------------------------------------------------------------

def color_scheme() -> int | None:
    """The desktop's own answer: 1 dark, 2 light, 0 none. None when it can't be asked."""
    ask = ("org.freedesktop.appearance", "color-scheme")
    try:
        with bus.connect() as session:
            for method in ("ReadOne", "Read"):         # Read wraps the value in two variants
                try:
                    found = session.call(bus.PORTAL, bus.PORTAL_PATH,
                                         "org.freedesktop.portal.Settings", method, "ss", ask)[0]
                except BusError:
                    continue
                return found if isinstance(found, int) and not isinstance(found, bool) else None
    except BusError:
        pass
    return None


def _is_dark() -> bool | None:
    scheme = color_scheme()
    return None if scheme is None else scheme == 1       # "no preference" is the light look


def _kde_scheme() -> str:
    for program in ("kreadconfig6", "kreadconfig5"):
        if proc.which(program):
            done = proc.run([program, "--group", "General", "--key", "ColorScheme"], timeout=3.0)
            return done.out.strip() if done.ok else ""
    return ""


def _dark_reason() -> str:
    found = sessions.detect()
    if found.desktop == "kde":
        return "" if proc.which("plasma-apply-colorscheme") else (
            "Harbor needs the plasma-apply-colorscheme program (part of Plasma) to change dark mode.")
    if found.desktop == "gnome":
        return "" if proc.which("gsettings") else (
            "Harbor needs the gsettings program (the libglib2.0-bin package) to change dark mode.")
    if found.desktop in ("sway", "hyprland", "niri"):
        return "" if _gsettings_has(INTERFACE_SCHEMA, "color-scheme") else (
            f"Harbor needs the gsettings program and the GNOME desktop settings to change dark mode on {found.name}.")
    return f"Harbor doesn't know how to change dark mode on {found.name}."


def _dark_mode(on: bool) -> str:
    found, note = sessions.detect(), ""
    if found.desktop == "kde":
        current = _kde_scheme()
        if not current:
            return "(Harbor couldn't tell which color scheme this desktop uses, so it didn't change it.)"
        if not current.startswith("Breeze"):
            return ("(This desktop uses a color scheme of your own, and Harbor won't replace it. "
                    "Change it in System Settings.)")
        done = proc.run(["plasma-apply-colorscheme", "BreezeDark" if on else "BreezeLight"], timeout=10.0)
    else:
        done = proc.run(["gsettings", "set", INTERFACE_SCHEMA, "color-scheme",
                         "prefer-dark" if on else "default"], timeout=5.0)
        if found.desktop != "gnome":
            note = " It applies to apps that follow it."
    if not done.ok:
        return f"(I couldn't change dark mode: {done.why.rstrip('.')}.)"
    return _outcome("dark_mode", on, _settle(_is_dark, on), note)


# -- Do Not Disturb -------------------------------------------------------------------

def _mako_configs() -> list[Path]:
    home = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    dirs = [home, *(os.environ.get("XDG_CONFIG_DIRS") or "/etc/xdg").split(":")]
    return [Path(d) / "mako" / "config" for d in dirs if d]


def _mako_has_mode() -> bool:
    for path in _mako_configs():
        try:
            if re.search(r"^\s*\[mode=do-not-disturb\]", path.read_text(errors="replace"), re.M):
                return True
        except OSError:
            continue
    return False


def _dnd_kind() -> tuple[str, str]:
    """(kind, "") of the notification server and the program that controls it, or ("", reason)."""
    try:
        with bus.connect() as session:
            name = session.call(NOTIFICATIONS, "/org/freedesktop/Notifications", NOTIFICATIONS,
                                "GetServerInformation")[0]
    except BusError:
        return "", "Harbor can't find this desktop's notification server, so it can't turn Do Not Disturb on."
    name = " ".join("".join(c if c.isprintable() else " " for c in str(name)).split())[:40]
    lowered = name.lower()
    needs = {"dunst": "dunstctl", "swaync": "swaync-client", "mako": "makoctl"}
    kind = ("gnome" if "gnome" in lowered else
            "dunst" if "dunst" in lowered else
            "swaync" if "swaync" in lowered or "sway notification" in lowered else
            "mako" if "mako" in lowered else
            "xfce" if "xfce" in lowered else "")
    if not kind:
        return "", f"Harbor can't change Do Not Disturb with the notification server this desktop uses ({name})."
    if kind == "gnome" and not _gsettings_has(NOTIFY_SCHEMA, "show-banners"):
        return "", "Harbor needs the gsettings program (the libglib2.0-bin package) to change Do Not Disturb."
    if kind == "xfce" and not proc.which("xfconf-query"):
        return "", "Harbor needs the xfconf-query program (the xfconf package) to change Do Not Disturb."
    if kind in needs and not proc.which(needs[kind]):
        return "", f"Harbor needs the {needs[kind]} program to change Do Not Disturb."
    if kind == "mako" and not _mako_has_mode():
        return "", ("Harbor can turn Do Not Disturb on in mako only if its config has a do-not-disturb "
                    "mode. Add a [mode=do-not-disturb] section to the mako config.")
    return kind, ""


def _truth(done: proc.Result) -> bool | None:
    word = done.out.strip().lower()
    return True if done.ok and word == "true" else False if done.ok and word == "false" else None


def _dnd_read(kind: str) -> bool | None:
    if kind == "gnome":
        banners = _gsettings_get(NOTIFY_SCHEMA, "show-banners")
        return None if banners not in ("true", "false") else banners == "false"
    if kind == "dunst":
        return _truth(proc.run(["dunstctl", "is-paused"], timeout=3.0))
    if kind == "swaync":
        return _truth(proc.run(["swaync-client", "-D"], timeout=3.0))
    if kind == "mako":
        done = proc.run(["makoctl", "mode"], timeout=3.0)
        return "do-not-disturb" in done.out.split() if done.ok else None
    return _truth(proc.run(["xfconf-query", "-c", "xfce4-notifyd", "-p", "/do-not-disturb"], timeout=3.0))


def _dnd_write(kind: str, on: bool) -> proc.Result:
    flag = "true" if on else "false"
    argv = {
        "gnome": ["gsettings", "set", NOTIFY_SCHEMA, "show-banners", "false" if on else "true"],
        "dunst": ["dunstctl", "set-paused", flag],
        "swaync": ["swaync-client", "-dn" if on else "-df"],
        "mako": ["makoctl", "mode", "-a" if on else "-r", "do-not-disturb"],
        "xfce": ["xfconf-query", "-c", "xfce4-notifyd", "-p", "/do-not-disturb", "-n", "-t", "bool", "-s", flag],
    }[kind]
    return proc.run(argv, timeout=5.0)


def dnd_state() -> tuple[bool | None, str]:
    """(on, "") from the notification server, or (None, why it can't be known)."""
    kind, reason = _dnd_kind()
    return (None, reason) if not kind else (_dnd_read(kind), "")


def _do_not_disturb(on: bool) -> str:
    kind, reason = _dnd_kind()
    if not kind:
        return f"({reason})"
    done = _dnd_write(kind, on)
    if not done.ok:
        return f"(I couldn't change Do Not Disturb: {done.why.rstrip('.')}.)"
    return _outcome("do_not_disturb", on, _settle(lambda: _dnd_read(kind), on))


# -- screen reader and mute -----------------------------------------------------------

def _screen_reader_reason() -> str:
    if not _gsettings_has(A11Y_SCHEMA, "screen-reader-enabled"):
        return "Harbor can switch the screen reader only through the GNOME accessibility setting, which this desktop doesn't have."
    return "" if proc.which("orca") else "Harbor needs the Orca screen reader (the orca package) to turn it on."


def _screen_reader_state() -> bool | None:
    value = _gsettings_get(A11Y_SCHEMA, "screen-reader-enabled")
    return None if value not in ("true", "false") else value == "true"


def _screen_reader(on: bool) -> str:
    done = proc.run(["gsettings", "set", A11Y_SCHEMA, "screen-reader-enabled",
                     "true" if on else "false"], timeout=5.0)
    if not done.ok:
        return f"(I couldn't change the screen reader: {done.why.rstrip('.')}.)"
    return _outcome("screen_reader", on, _settle(_screen_reader_state, on))


# -- the public part ------------------------------------------------------------------

_REASONS = {"wifi": _wifi_reason, "bluetooth": _bluetooth_reason, "do_not_disturb": lambda: _dnd_kind()[1],
            "dark_mode": _dark_reason, "screen_reader": _screen_reader_reason,
            "mute": levels.audio_reason}
_CHANGES = {"wifi": _wifi, "bluetooth": _bluetooth, "do_not_disturb": _do_not_disturb,
            "dark_mode": _dark_mode, "screen_reader": _screen_reader, "mute": levels.set_mute}


def available() -> dict[str, str]:
    return {key: reason() for key, reason in _REASONS.items()}


def toggle(setting: str, on: bool) -> str:
    from service.tools.system_extras import setting_key
    key = setting_key(setting)
    key = "screen_reader" if key == "voiceover" else key      # the Mac's name for it
    if key not in _CHANGES:
        shown = " ".join("".join(c if c.isprintable() else " " for c in str(setting)).split())[:40]
        return f"(error: I can't turn {shown!r} on or off. Options: {', '.join(_NAMES)}.)"
    try:
        reason = _REASONS[key]()
        if reason:
            return f"({reason})"
        return _CHANGES[key](bool(on))
    except BusError as exc:
        return _refused(key, exc)
