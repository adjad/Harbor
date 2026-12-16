"""Which desktop this session is, read from its environment."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

APP_ID = "com.harbor.assistant"


def is_harbor(app_id: str) -> bool:
    """Whether an app id, unit or desktop entry name is Harbor's own, in any case
    ("Com.harbor.assistant"), with or without ".desktop"."""
    name, own = (app_id or "").casefold().removesuffix(".desktop"), APP_ID.casefold()
    return name == own or name.startswith(own + ".")

# XDG_CURRENT_DESKTOP entries (a colon-separated list, most specific first) and the family
# whose programs and settings they share.
_FAMILIES = (
    ("gnome", "gnome"), ("ubuntu", "gnome"), ("kde", "kde"), ("cosmic", "cosmic"),
    ("sway", "sway"), ("hyprland", "hyprland"), ("niri", "niri"), ("xfce", "xfce"),
    ("x-cinnamon", "cinnamon"), ("cinnamon", "cinnamon"), ("mate", "mate"),
    ("budgie", "budgie"), ("pantheon", "pantheon"), ("lxqt", "lxqt"),
)
NAMES = {"gnome": "GNOME", "kde": "KDE Plasma", "cosmic": "COSMIC", "sway": "Sway",
         "hyprland": "Hyprland", "niri": "niri", "xfce": "Xfce", "cinnamon": "Cinnamon",
         "mate": "MATE", "budgie": "Budgie", "pantheon": "Pantheon", "lxqt": "LXQt"}


@dataclass(frozen=True)
class Session:
    desktop: str        # one of NAMES, or "" when it isn't one Harbor knows
    wayland: bool
    x11: bool           # an X server is the session itself, not XWayland beside Wayland
    runtime_dir: str

    @property
    def name(self) -> str:
        return NAMES.get(self.desktop, "this desktop")

    @property
    def graphical(self) -> bool:
        return self.wayland or self.x11


def detect(environ=None) -> Session:
    env = os.environ if environ is None else environ
    wayland = bool(env.get("WAYLAND_DISPLAY")) or env.get("XDG_SESSION_TYPE") == "wayland"
    entries = [e for e in env.get("XDG_CURRENT_DESKTOP", "").lower().split(":") if e]
    # Budgie and Pantheon also list GNOME: the first entry Harbor knows that isn't GNOME wins.
    known = [family for entry in entries for name, family in _FAMILIES if entry == name]
    desktop = next((f for f in known if f != "gnome"), known[0] if known else "")
    # A compositor started from a plain login may set no desktop name, but always its socket.
    if not desktop:
        desktop = ("sway" if env.get("SWAYSOCK") else
                   "hyprland" if env.get("HYPRLAND_INSTANCE_SIGNATURE") else
                   "niri" if env.get("NIRI_SOCKET") else "")
    return Session(desktop=desktop, wayland=wayland,
                   x11=bool(env.get("DISPLAY")) and not wayland,
                   runtime_dir=env.get("XDG_RUNTIME_DIR", ""))


def private_dir(environ=None) -> Path:
    """A folder only this user can read, for a file handed to another program for a moment."""
    env = os.environ if environ is None else environ
    base = env.get("XDG_RUNTIME_DIR", "")
    if not base or not os.path.isabs(base):
        raise OSError("this session has no private runtime folder (XDG_RUNTIME_DIR)")
    folder = Path(base) / "harbor" / "desktop"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = folder.lstat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077 or folder.is_symlink():
        raise OSError(f"{folder} is not private to this user")
    return folder
