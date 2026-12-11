"""The four keys that open Harbor: ask, voice, look and search.

The chain, first that works wins: the desktop's GlobalShortcuts portal, then a key grab on X11,
then the GNOME extension, then a line the person puts in their own settings that runs
`harbor ctl <action>`. Nothing here imports `gi` until it is used, so the key and line logic can
be tested without a display.
"""
from __future__ import annotations

import os
import re
import uuid
from dataclasses import dataclass
from typing import Any, Callable

ACTIONS = ("ask", "voice", "look", "search")
LABELS = {"ask": "Ask Harbor", "voice": "Ask by voice", "look": "Look at the screen", "search": "Search"}

PORTAL_NAME = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
PORTAL_IFACE = "org.freedesktop.portal.GlobalShortcuts"
REGISTRY = "org.freedesktop.host.portal.Registry"
APP_ID = "com.harbor.assistant"

_MODS = ("ctrl", "alt", "shift", "super")
_MOD_NAMES = {"control": "ctrl", "ctrl": "ctrl", "primary": "ctrl", "alt": "alt", "mod1": "alt", "meta": "alt",
              "shift": "shift", "super": "super", "mod4": "super", "logo": "super", "win": "super"}
_NAMED = {"space": ("space", 0x20, "Space"), "return": ("Return", 0xFF0D, "Enter"), "enter": ("Return", 0xFF0D, "Enter"),
          "tab": ("Tab", 0xFF09, "Tab"), "escape": ("Escape", 0xFF1B, "Esc"), "esc": ("Escape", 0xFF1B, "Esc"),
          "backspace": ("BackSpace", 0xFF08, "Backspace"), "delete": ("Delete", 0xFFFF, "Delete"),
          "insert": ("Insert", 0xFF63, "Insert"), "home": ("Home", 0xFF50, "Home"), "end": ("End", 0xFF57, "End"),
          "left": ("Left", 0xFF51, "Left"), "up": ("Up", 0xFF52, "Up"), "right": ("Right", 0xFF53, "Right"),
          "down": ("Down", 0xFF54, "Down"), "page_up": ("Page_Up", 0xFF55, "Page Up"),
          "page_down": ("Page_Down", 0xFF56, "Page Down"), "print": ("Print", 0xFF61, "Print")}
_X_MASK = {"shift": 1, "ctrl": 4, "alt": 8, "super": 64}


def _key_name(text: str) -> str | None:
    """A key as GTK and X spell it: letters lower case, F5, Page_Up. None when it is not a key."""
    text = text.strip()
    if len(text) == 1 and text.isprintable() and text != " ":
        return text.lower()
    if text.lower() in _NAMED:
        return _NAMED[text.lower()][0]
    if re.fullmatch(r"[fF]([1-9]|1[0-9]|2[0-4])", text):
        return "F" + text[1:]
    return text if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", text) else None


@dataclass(frozen=True)
class Keys:
    """One shortcut: a key and the modifiers held with it."""

    key: str
    mods: frozenset[str] = frozenset()

    @classmethod
    def make(cls, key: str, *mods: str) -> "Keys | None":
        name = _key_name(key)
        if name and name.lower() in _MOD_NAMES:
            return None
        found = {_MOD_NAMES.get(m.lower()) for m in mods}
        return cls(name, frozenset(found)) if name and None not in found else None

    @classmethod
    def parse_gtk(cls, text: str) -> "Keys | None":
        """"<Control><Alt>space"."""
        match = re.fullmatch(r"((?:<[A-Za-z0-9_]+>)*)(\S+)", text.strip())
        if not match:
            return None
        return cls.make(match.group(2), *re.findall(r"<([A-Za-z0-9_]+)>", match.group(1)))

    @classmethod
    def parse_portal(cls, text: str) -> "Keys | None":
        """"CTRL+ALT+space" (the portal's spelling), or the words, "Ctrl+Alt+Space"."""
        parts = [p for p in text.strip().split("+") if p]
        if not parts or text.strip().endswith("+"):
            return None
        ignored = {"num", "caps"}
        return cls.make(parts[-1], *[p for p in parts[:-1] if p.lower() not in ignored])

    @classmethod
    def parse(cls, text: str) -> "Keys | None":
        return cls.parse_gtk(text) if text.lstrip().startswith("<") else cls.parse_portal(text)

    @classmethod
    def from_x(cls, keysym: int, mask: int) -> "Keys | None":
        for name, (canonical, value, _) in _NAMED.items():
            if value == keysym and name == canonical.lower():
                key = canonical
                break
        else:
            if 0xFFBE <= keysym <= 0xFFBE + 11:
                key = f"F{keysym - 0xFFBD}"
            elif 0x21 <= keysym <= 0x7E:
                key = chr(keysym).lower()
            else:
                return None
        return cls(key, frozenset(m for m, bit in _X_MASK.items() if mask & bit))

    def _ordered(self) -> list[str]:
        return [m for m in _MODS if m in self.mods]

    def gtk(self) -> str:
        names = {"ctrl": "Control", "alt": "Alt", "shift": "Shift", "super": "Super"}
        return "".join(f"<{names[m]}>" for m in self._ordered()) + self.key

    def portal(self) -> str:
        names = {"ctrl": "CTRL", "alt": "ALT", "shift": "SHIFT", "super": "LOGO"}
        return "+".join([names[m] for m in self._ordered()] + [self.key])

    def words(self) -> str:
        """"Ctrl+Alt+Space"."""
        names = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "super": "Super"}
        named = _NAMED.get(self.key.lower())
        last = named[2] if named else (self.key.upper() if len(self.key) == 1 else self.key.replace("_", " "))
        return "+".join([names[m] for m in self._ordered()] + [last])

    def keysym(self) -> int:
        """The X keysym for this key, or 0 when only the server can say (ask `XDisplay.keysym`)."""
        named = _NAMED.get(self.key.lower())
        if named:
            return named[1]
        if re.fullmatch(r"F([1-9]|1[0-2])", self.key):
            return 0xFFBD + int(self.key[1:])
        return ord(self.key) if len(self.key) == 1 and 0x21 <= ord(self.key) <= 0x7E else 0

    def x(self) -> tuple[int, int]:
        """(keysym, modifier mask) as XGrabKey wants them."""
        return self.keysym(), sum(_X_MASK[m] for m in self.mods)


DEFAULTS = {
    "ask": Keys.make("space", "ctrl", "alt"),
    "voice": Keys.make("space", "ctrl", "alt", "shift"),
    "look": Keys.make("l", "ctrl", "alt"),
    "search": Keys.make("f", "ctrl", "alt"),
}


# ---- the line for a desktop that sets nothing itself

def desktop_name(raw: str) -> str:
    """One of sway, i3, hyprland, niri, cosmic, xfce, mate, cinnamon, kde, gnome or other."""
    found = {"sway", "i3", "hyprland", "niri", "cosmic", "xfce", "mate", "cinnamon", "kde", "gnome"}
    for word in re.split(r"[:;\s]+", raw.lower()):
        word = {"x-cinnamon": "cinnamon", "plasma": "kde", "gnome-classic": "gnome", "ubuntu": "gnome"}.get(word, word)
        if word in found:
            return word
    return "other"


def manual_line(desktop: str, action: str, session_type: str = "") -> str:
    """The one line, or the place in settings, that makes `keys` run `harbor ctl <action>`."""
    keys = DEFAULTS[action]
    run = f"harbor ctl {action}"
    name = desktop_name(desktop)
    lower = "+".join(keys._ordered() + [keys.key])
    where = {
        "cosmic": f"Settings > Keyboard > Custom shortcuts: add one of type Spawn, {keys.words()}, command {run}",
        "xfce": f"Settings > Keyboard > Application Shortcuts: add {keys.words()} running {run}",
        "mate": f"Keyboard Shortcuts > Add: command {run}, keys {keys.words()}",
        "cinnamon": f"Keyboard > Shortcuts > Custom Shortcuts: add {keys.words()} running {run}",
        "kde": f"System Settings > Keyboard > Shortcuts > Add New > Command: {keys.words()} running {run}",
        "gnome": f"Settings > Keyboard > Keyboard Shortcuts > Custom Shortcuts: add {keys.words()} running {run}",
    }
    if name in ("sway", "i3"):
        return f"bindsym {lower} exec {run}"
    if name == "hyprland":
        return f"bind = {' '.join(m.upper() for m in keys._ordered())}, {keys.key}, exec, {run}"
    if name == "niri":
        return f'{keys.words()} {{ spawn "harbor" "ctl" "{action}"; }}'
    if name in where:
        return where[name]
    place = "window manager's config" if session_type == "x11" else "compositor's config"
    return f"Bind {keys.words()} to `{run}` in your desktop's keyboard settings or your {place}."


# ---- the portal

def new_token(prefix: str = "harbor") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def request_path(unique_name: str, token: str) -> str:
    """Where the portal will answer a call made from `unique_name` with `handle_token` = token."""
    sender = unique_name.lstrip(":").replace(".", "_")
    return f"{PORTAL_PATH}/request/{sender}/{token}"


def shortcut_entries(wanted: dict[str, Keys], ids: list[str]) -> list[tuple[str, dict[str, str]]]:
    """The (id, properties) pairs BindShortcuts takes, for the given ids."""
    return [(a, {"description": LABELS[a], "preferred_trigger": wanted[a].portal()}) for a in ids]


def parse_shortcuts(items: list) -> dict[str, str]:
    """{id: trigger_description} from an unpacked a(sa{sv})."""
    return {sid: str(props.get("trigger_description", "")) for sid, props in items}


def own_connection(shared: Any) -> Any:
    """A connection to the session bus for the shortcuts alone. The portal lets a program say which
    app it is only before any other portal call on the same connection, and GTK makes such calls on
    the shared one."""
    from gi.repository import Gio, GLib
    try:
        address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
        return Gio.DBusConnection.new_for_address_sync(
            address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None)
    except GLib.Error:
        return shared


class PortalHotkeys:
    """The GlobalShortcuts portal over a Gio.DBusConnection of its own. All calls are asynchronous.

    A session starts with no working keys: GNOME and Hyprland only set them when it is bound, also
    the ones agreed to long ago. KDE forgets every key a bind leaves out. So each session binds all
    four. Desktops show their dialog only for keys the person has not answered for yet."""

    def __init__(self, bus: Any, wanted: Callable[[], dict[str, Keys]], fired: Callable[[str, str], None],
                 changed: Callable[[], None]) -> None:
        self.bus, self.wanted, self.fired, self.changed = bus, wanted, fired, changed
        self.version = 0
        self.session = ""
        self.bound: dict[str, str] = {}
        """Ids the portal knows, with the words for their keys ("" when no keys are set)."""
        self.failed: set[str] = set()
        self.reason = ""
        self.gone = False
        self.lost: Callable[[], None] = lambda: None
        """Called when the portal went away and came back: every session went with it."""
        self._subs: list[int] = []
        self._bound_once = False
        self._vanished = False

    def registered(self, action: str) -> bool:
        return bool(self.bound.get(action))

    def missing(self) -> list[str]:
        return [a for a in ACTIONS if a not in self.bound]

    def start(self, ready: Callable[[bool], None] | None = None) -> None:
        """Says which app this is, finds the portal, opens a session and lists what is known.
        `ready(True)` when done, `ready(False)` after giving up (see `reason`)."""
        from gi.repository import Gio, GLib
        done = ready or (lambda ok: None)

        def registered(bus, result):
            try:
                bus.call_finish(result)
            except GLib.Error:
                pass        # a portal before 1.20 has no registry and goes by how Harbor was started
            self.bus.call(PORTAL_NAME, PORTAL_PATH, "org.freedesktop.DBus.Properties", "Get",
                          GLib.Variant("(ss)", (PORTAL_IFACE, "version")), GLib.VariantType("(v)"),
                          Gio.DBusCallFlags.NONE, -1, None, got_version)

        def got_version(bus, result):
            try:
                self.version = int(bus.call_finish(result).unpack()[0])
            except (GLib.Error, TypeError, ValueError):
                self._give_up("This desktop has no shortcut service.", done)
                return
            self._subscribe()
            self._create_session(lambda ok: self._listed(ok, done))

        self.bus.call(PORTAL_NAME, PORTAL_PATH, REGISTRY, "Register", GLib.Variant("(sa{sv})", (APP_ID, {})), None,
                      Gio.DBusCallFlags.NONE, -1, None, registered)

    @property
    def asked(self) -> bool:
        """This session's keys have been asked for, so the desktop's own window can change them."""
        return self._bound_once

    def bind(self, ready: Callable[[int], None] | None = None) -> None:
        """Asks for all four keys; the desktop may show a dialog. `ready` gets the portal's answer:
        0 yes, 1 no, 2 an error (GNOME's no). A second try needs a new session."""
        done = ready or (lambda answer: None)
        if self._bound_once:
            self._close_session()
            self._create_session(lambda ok: self._bind_now(done) if ok else done(2))
        else:
            self._bind_now(done)

    def configure(self, done: Callable[[bool], None], activation_token: str = "") -> None:
        """The desktop's own window for changing the keys (portal version 2 and later)."""
        from gi.repository import Gio, GLib
        if self.version < 2 or not self.session:
            done(False)
            return
        options = {"activation_token": GLib.Variant("s", activation_token)} if activation_token else {}

        def finished(bus, result):
            try:
                bus.call_finish(result)
                done(True)
            except GLib.Error:
                done(False)

        self.bus.call(PORTAL_NAME, PORTAL_PATH, PORTAL_IFACE, "ConfigureShortcuts",
                      GLib.Variant("(osa{sv})", (self.session, "", options)), None,
                      Gio.DBusCallFlags.NONE, -1, None, finished)

    def stop(self) -> None:
        for sub in self._subs:
            self.bus.signal_unsubscribe(sub)
        self._subs.clear()
        self._close_session()

    # ---- steps

    def _give_up(self, reason: str, done: Callable[[bool], None]) -> None:
        self.gone, self.reason = True, reason
        done(False)

    def _subscribe(self) -> None:
        from gi.repository import Gio
        none = Gio.DBusSignalFlags.NONE

        def activated(_c, _s, _p, _i, _n, params):
            session, shortcut, _time, options = params.unpack()
            if session == self.session and shortcut in ACTIONS:
                self.fired(shortcut, str(options.get("activation_token", "")))

        def changed(_c, _s, _p, _i, _n, params):
            session, items = params.unpack()
            if session == self.session:
                self.bound.update(parse_shortcuts(items))
                self.changed()

        def owner(_c, _s, _p, _i, _n, params):
            _name, _old, new = params.unpack()
            if not new:
                self._vanished = True
            elif self._vanished:
                self._vanished = False
                self.session = ""
                self.lost()

        self._subs += [self.bus.signal_subscribe("org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged",
                                                 "/org/freedesktop/DBus", PORTAL_NAME, none, owner),
                       self.bus.signal_subscribe(PORTAL_NAME, PORTAL_IFACE, "Activated", PORTAL_PATH, None, none, activated),
                       self.bus.signal_subscribe(PORTAL_NAME, PORTAL_IFACE, "ShortcutsChanged", PORTAL_PATH, None, none, changed)]

    def _request(self, method: str, make: Callable[[str], Any], done: Callable[[int, dict], None]) -> None:
        """Calls a method that answers through a Request: subscribes to the answer before calling."""
        from gi.repository import Gio, GLib
        token = new_token()
        path = request_path(self.bus.get_unique_name(), token)
        box: dict[str, Any] = {"sub": 0}

        def answered(_c, _s, _p, _i, _n, params):
            if box["sub"]:
                self.bus.signal_unsubscribe(box.pop("sub"))
                box["sub"] = 0
                response, results = params.unpack()
                done(response, results)

        def finished(bus, result):
            try:
                bus.call_finish(result)
            except GLib.Error as error:
                if box["sub"]:
                    self.bus.signal_unsubscribe(box["sub"])
                    box["sub"] = 0
                    done(2, {"error": error.message})

        box["sub"] = self.bus.signal_subscribe(PORTAL_NAME, "org.freedesktop.portal.Request", "Response", path, None,
                                               Gio.DBusSignalFlags.NONE, answered)
        self.bus.call(PORTAL_NAME, PORTAL_PATH, PORTAL_IFACE, method, make(token), None,
                      Gio.DBusCallFlags.NONE, -1, None, finished)

    def _create_session(self, then: Callable[[bool], None]) -> None:
        from gi.repository import GLib

        def make(token):
            return GLib.Variant("(a{sv})", ({"handle_token": GLib.Variant("s", token),
                                             "session_handle_token": GLib.Variant("s", new_token("session"))},))

        def answered(response, results):
            self.session = str(results.get("session_handle", "")) if response == 0 else ""
            if not self.session:
                self.gone, self.reason = True, "The shortcut service would not start a session."
            then(bool(self.session))

        self._request("CreateSession", make, answered)

    def _listed(self, ok: bool, done: Callable[[bool], None]) -> None:
        from gi.repository import GLib
        if not ok:
            done(False)
            return

        def make(token):
            return GLib.Variant("(oa{sv})", (self.session, {"handle_token": GLib.Variant("s", token)}))

        def answered(response, results):
            if response == 0:
                self.bound = parse_shortcuts(results.get("shortcuts", []))
            done(True)

        self._request("ListShortcuts", make, answered)

    def _bind_now(self, done: Callable[[int], None]) -> None:
        from gi.repository import GLib
        self._bound_once = True

        def make(token):
            entries = [(sid, {k: GLib.Variant("s", v) for k, v in props.items()})
                       for sid, props in shortcut_entries(self.wanted(), list(ACTIONS))]
            return GLib.Variant("(oa(sa{sv})sa{sv})", (self.session, entries, "", {"handle_token": GLib.Variant("s", token)}))

        def answered(response, results):
            if response == 0:
                self.bound = parse_shortcuts(results.get("shortcuts", []))
            self.failed = {a for a in ACTIONS if not self.registered(a)}
            self.changed()
            done(response)

        self._request("BindShortcuts", make, answered)

    def _close_session(self) -> None:
        if self.session:
            from gi.repository import Gio
            self.bus.call(PORTAL_NAME, self.session, "org.freedesktop.portal.Session", "Close", None, None,
                          Gio.DBusCallFlags.NONE, -1, None, None)
            self.session = ""


# ---- X11

class X11Hotkeys:
    """Grabs the keys on the root window of an `XDisplay`."""

    def __init__(self, xdisplay: Any, wanted: Callable[[], dict[str, Keys]], fired: Callable[[str, str], None]) -> None:
        self.xd, self.wanted, self.fired = xdisplay, wanted, fired
        self.state: dict[str, str] = {}
        """"on" or "failed" for each action."""
        self.reason: dict[str, str] = {}
        self._grabs: dict[str, tuple[int, int]] = {}
        self._unlisten: Callable[[], None] | None = None

    def start(self) -> None:
        self._unlisten = self.xd.listen(self._event)
        self.grab_all()

    def grab_all(self) -> None:
        """Grabs every key not held yet; also the way to try the taken ones again."""
        for action, keys in self.wanted().items():
            if self.state.get(action) != "on":
                self.grab(action, keys)

    def grab(self, action: str, keys: Keys) -> bool:
        self.release(action)
        keysym, mask = keys.x()
        keycode = self.xd.keycode(keysym or self.xd.keysym(keys.key))
        if not keycode:
            self.state[action], self.reason[action] = "failed", "This keyboard has no such key."
        elif self.xd.grab_key(keycode, mask):
            self._grabs[action] = (keycode, mask)
            self.state[action], self.reason[action] = "on", ""
        else:
            self.state[action], self.reason[action] = "failed", "Another program already uses these keys."
        return self.state[action] == "on"

    def release(self, action: str) -> None:
        held = self._grabs.pop(action, None)
        if held:
            self.xd.ungrab_key(*held)
        self.state.pop(action, None)

    def stop(self) -> None:
        for action in list(self._grabs):
            self.release(action)
        if self._unlisten:
            self._unlisten()
            self._unlisten = None

    def _event(self, event: Any) -> None:
        if event.kind != "key":
            return
        mask = event.state & 0x4D
        for action, (keycode, wanted) in self._grabs.items():
            if keycode == event.keycode and wanted == mask:
                self.fired(action, "")
                return


def capture_keys(parent: Any, done: Callable[["Keys | None"], None]) -> None:
    """A small window that waits for the next key combination. `done(None)` when cancelled."""
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gdk, Gtk
    window = Gtk.Window(title="Change keys", modal=True, resizable=False)
    if parent is not None:
        window.set_transient_for(parent.get_root() if hasattr(parent, "get_root") else parent)
    label = Gtk.Label(label="Press the new keys.\nEsc cancels.", justify=Gtk.Justification.CENTER)
    for side in ("top", "bottom", "start", "end"):
        getattr(label, f"set_margin_{side}")(24)
    window.set_child(label)
    state = {"open": True}

    def finish(keys):
        if state["open"]:
            state["open"] = False
            window.destroy()
            done(keys)

    def pressed(_controller, keyval, _code, modifiers):
        if keyval == Gdk.KEY_Escape:
            finish(None)
            return True
        modifiers &= Gtk.accelerator_get_default_mod_mask()
        if Gtk.accelerator_valid(keyval, modifiers):
            keys = Keys.parse_gtk(Gtk.accelerator_name(keyval, modifiers))
            if keys and keys.mods & {"ctrl", "alt", "super"}:
                finish(keys)
        return True

    controller = Gtk.EventControllerKey()
    controller.connect("key-pressed", pressed)
    window.add_controller(controller)
    window.connect("close-request", lambda _w: finish(None) or False)
    window.present()


# ---- the chain

class Hotkeys:
    """Whichever of the four ways works on this desktop, behind one set of rows. `bus` is the
    portal's own connection (`own_connection`); `answered(yes)` hears what the person told the
    desktop, so that a no is not asked again at the next start.

    `chosen` maps an action to the GTK accelerator the person picked; `save(action, accel)` stores a
    new one. `fired(action, activation_token)` and `changed()` are set by the shell."""

    def __init__(self, bus: Any = None, xdisplay: Any = None, chosen: dict[str, str] | None = None,
                 save: Callable[[str, str], None] | None = None, desktop: str | None = None,
                 session_type: str | None = None, answered: Callable[[bool], None] | None = None) -> None:
        self.bus, self.xd, self.save = bus, xdisplay, save or (lambda action, accel: None)
        self.answered = answered or (lambda yes: None)
        self.chosen = dict(chosen or {})
        self.desktop = os.environ.get("XDG_CURRENT_DESKTOP", "") if desktop is None else desktop
        self.session_type = os.environ.get("XDG_SESSION_TYPE", "") if session_type is None else session_type
        self.fired: Callable[[str, str], None] = lambda action, token: None
        self.changed: Callable[[], None] = lambda: None
        self.backend = ""
        """"portal", "x11", "extension", "manual", or "" before `start`."""
        self.portal: PortalHotkeys | None = None
        self.x11: X11Hotkeys | None = None
        self._extension = self._asking = False
        self._notes: dict[str, str] = {}

    def keys(self) -> dict[str, Keys]:
        return {a: Keys.parse(self.chosen.get(a, "")) or DEFAULTS[a] for a in ACTIONS}

    def _fire(self, action: str, token: str) -> None:
        self.fired(action, token)

    def start(self, ask: bool = False) -> None:
        """Picks the way. With `ask` the portal sets the keys, and the desktop asks the person about
        any it has not asked about before. Without it the keys wait for `bind`."""
        self.stop()
        if self.bus is not None:
            self.portal = PortalHotkeys(self.bus, self.keys, self._fire, self._tell)
            self.portal.lost = lambda: self.start(self._asking)
            self._asking = ask
            self.portal.start(self._portal_ready)
        else:
            self._after_portal()

    def bind(self, done: Callable[[], None] = lambda: None) -> None:
        """Asks for the keys (the desktop may show a dialog), or tries a taken key again."""
        if self.backend == "portal" and self.portal:
            self._asking = True
            self.portal.bind(lambda answer: self._bound(answer, done))
        elif self.backend == "x11" and self.x11:
            self.x11.grab_all()
            self._tell()
            done()

    def _bound(self, answer: int, done: Callable[[], None]) -> None:
        """GNOME answers a closed dialog with an error, so anything but a yes is a no, and no other
        way takes the keys after one. The rows show the line the person can add instead."""
        self._asking = answer == 0
        self.answered(answer == 0)
        done()

    def stop(self) -> None:
        for part in (self.portal, self.x11):
            if part:
                part.stop()
        self.portal = self.x11 = None
        self.backend = ""

    def set_from_extension(self, active: bool) -> None:
        """The GNOME extension is running and has taken the keys."""
        self._extension = active
        if self.backend in ("manual", "extension"):
            self.backend = "extension" if active else "manual"
            self._tell()

    def _tell(self) -> None:
        self.changed()

    def _portal_ready(self, ok: bool) -> None:
        if not ok:
            self._without_portal()
            return
        self.backend = "portal"
        self._tell()
        if self._asking:
            self.bind()

    def _without_portal(self) -> None:
        self.portal.stop()
        self.portal = None
        self._after_portal()

    def _after_portal(self) -> None:
        if self.xd is not None:
            self.x11 = X11Hotkeys(self.xd, self.keys, self._fire)
            self.x11.start()
            self.backend = "x11"
        else:
            self.backend = "extension" if self._extension else "manual"
        self._tell()

    # ---- what the shell shows

    def rows(self) -> list[dict]:
        return [self._row(a) for a in ACTIONS]

    def _row(self, action: str) -> dict:
        keys = self.keys()[action]
        row = {"id": action, "label": LABELS[action], "keys": keys.words(), "state": "off", "detail": ""}
        line = manual_line(self.desktop, action, self.session_type)
        if self.backend == "portal" and self.portal:
            if self.portal.registered(action):
                row.update(state="on", keys=self.portal.bound[action])
            elif action in self.portal.failed:
                row.update(state="failed", detail=f"Your desktop did not set these keys. {line}")
            else:
                row["detail"] = f"Your desktop has not answered yet. {line}" if self.portal.asked else "Not set yet."
        elif self.backend == "x11" and self.x11:
            on = self.x11.state.get(action) == "on"
            row.update(state="on" if on else "failed", detail=self.x11.reason.get(action, ""))
        elif self.backend == "extension":
            row["state"] = "on"
        elif self.backend == "manual":
            row.update(state="manual", detail=line)
        row["detail"] = self._notes.get(action) or row["detail"]
        return row

    def change(self, action: str, parent_widget: Any, done: Callable[[dict], None]) -> None:
        """Lets the person pick other keys; `done` gets the action's new row."""
        self._notes.pop(action, None)

        def finish(note: str = "") -> None:
            if note:
                self._notes[action] = note
            done(self._row(action))
            self._tell()

        if self.backend == "portal" and self.portal:
            if not self.portal.asked or not self.portal.registered(action):
                self.bind(finish)
            elif self.portal.version >= 2:
                self.portal.configure(lambda ok: finish("" if ok else "Your desktop would not open its shortcut window."))
            else:
                finish("Change these in your desktop's keyboard settings.")
        elif self.backend == "x11" and self.x11:
            capture_keys(parent_widget, lambda keys: self._picked(action, keys, finish))
        else:
            finish()

    def _picked(self, action: str, keys: "Keys | None", finish: Callable[..., None]) -> None:
        if keys is None:
            finish()
            return
        if any(other != action and k == keys for other, k in self.keys().items()):
            finish("Another Harbor action already uses these keys.")
            return
        old = self.keys()[action]
        if self.x11.grab(action, keys):
            self.chosen[action] = keys.gtk()
            self.save(action, keys.gtk())
            finish()
        else:
            reason = self.x11.reason[action]
            self.x11.grab(action, old)
            finish(reason)
