"""Harbor's status icon, written straight against D-Bus.

Two objects on the shell's session connection: the StatusNotifierItem at /StatusNotifierItem
and its menu (com.canonical.dbusmenu) at /MenuBar. The menu's numbering and layout are plain
Python in `MenuModel`; only `Tray` touches `gi`, and it imports it when used.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Callable

from . import trayicon
from .status import Status

ITEM_IFACE = "org.kde.StatusNotifierItem"
ITEM_PATH = "/StatusNotifierItem"
MENU_IFACE = "com.canonical.dbusmenu"
MENU_PATH = "/MenuBar"
WATCHER = "org.kde.StatusNotifierWatcher"
WATCHER_PATH = "/StatusNotifierWatcher"
PROPS_IFACE = "org.freedesktop.DBus.Properties"
NO_HOST_SECONDS = 3
PULSE_MS = 1000

ITEM_XML = """<node><interface name="org.kde.StatusNotifierItem">
<property name="Category" type="s" access="read"/><property name="Id" type="s" access="read"/>
<property name="Title" type="s" access="read"/><property name="Status" type="s" access="read"/>
<property name="WindowId" type="i" access="read"/>
<property name="IconName" type="s" access="read"/><property name="IconPixmap" type="a(iiay)" access="read"/>
<property name="OverlayIconName" type="s" access="read"/><property name="OverlayIconPixmap" type="a(iiay)" access="read"/>
<property name="AttentionIconName" type="s" access="read"/><property name="AttentionIconPixmap" type="a(iiay)" access="read"/>
<property name="AttentionMovieName" type="s" access="read"/>
<property name="ToolTip" type="(sa(iiay)ss)" access="read"/>
<property name="ItemIsMenu" type="b" access="read"/><property name="Menu" type="o" access="read"/>
<property name="XAyatanaLabel" type="s" access="read"/><property name="XAyatanaLabelGuide" type="s" access="read"/>
<method name="ContextMenu"><arg type="i" name="x" direction="in"/><arg type="i" name="y" direction="in"/></method>
<method name="Activate"><arg type="i" name="x" direction="in"/><arg type="i" name="y" direction="in"/></method>
<method name="SecondaryActivate"><arg type="i" name="x" direction="in"/><arg type="i" name="y" direction="in"/></method>
<method name="Scroll"><arg type="i" name="delta" direction="in"/><arg type="s" name="orientation" direction="in"/></method>
<signal name="NewTitle"/><signal name="NewIcon"/><signal name="NewAttentionIcon"/><signal name="NewOverlayIcon"/>
<signal name="NewToolTip"/><signal name="NewStatus"><arg type="s" name="status"/></signal>
<signal name="XAyatanaNewLabel"><arg type="s" name="label"/><arg type="s" name="guide"/></signal>
</interface></node>"""

MENU_XML = """<node><interface name="com.canonical.dbusmenu">
<property name="Version" type="u" access="read"/><property name="TextDirection" type="s" access="read"/>
<property name="Status" type="s" access="read"/><property name="IconThemePath" type="as" access="read"/>
<method name="GetLayout"><arg type="i" name="parentId" direction="in"/><arg type="i" name="recursionDepth" direction="in"/>
<arg type="as" name="propertyNames" direction="in"/><arg type="u" name="revision" direction="out"/>
<arg type="(ia{sv}av)" name="layout" direction="out"/></method>
<method name="GetGroupProperties"><arg type="ai" name="ids" direction="in"/><arg type="as" name="propertyNames" direction="in"/>
<arg type="a(ia{sv})" name="properties" direction="out"/></method>
<method name="GetProperty"><arg type="i" name="id" direction="in"/><arg type="s" name="name" direction="in"/>
<arg type="v" name="value" direction="out"/></method>
<method name="Event"><arg type="i" name="id" direction="in"/><arg type="s" name="eventId" direction="in"/>
<arg type="v" name="data" direction="in"/><arg type="u" name="timestamp" direction="in"/></method>
<method name="EventGroup"><arg type="a(isvu)" name="events" direction="in"/><arg type="ai" name="idErrors" direction="out"/></method>
<method name="AboutToShow"><arg type="i" name="id" direction="in"/><arg type="b" name="needUpdate" direction="out"/></method>
<method name="AboutToShowGroup"><arg type="ai" name="ids" direction="in"/><arg type="ai" name="updatesNeeded" direction="out"/>
<arg type="ai" name="idErrors" direction="out"/></method>
<signal name="ItemsPropertiesUpdated"><arg type="a(ia{sv})" name="updatedProps"/><arg type="a(ias)" name="removedProps"/></signal>
<signal name="LayoutUpdated"><arg type="u" name="revision"/><arg type="i" name="parent"/></signal>
<signal name="ItemActivationRequested"><arg type="i" name="id"/><arg type="u" name="timestamp"/></signal>
</interface></node>"""

# The D-Bus type of each menu property this module ever sends.
PROP_TYPES = {"label": "s", "enabled": "b", "visible": "b", "type": "s",
              "toggle-type": "s", "toggle-state": "i", "children-display": "s"}


@dataclass
class TrayItem:
    id: str
    title: str
    enabled: bool = True
    checked: bool | None = None
    separator: bool = False


class MenuModel:
    """Numbers the items and answers dbusmenu questions with plain data.

    Item 0 is the root. An item keeps its number while it stays in the menu, so a host that
    cached the layout still points at the right row after a refresh.
    """

    def __init__(self) -> None:
        self.revision = 1
        self._rows: list[tuple[int, TrayItem]] = []
        self._numbers: dict[str, int] = {}

    def update(self, items: list[TrayItem]) -> bool:
        """Take the new items. True when anything a host could see changed."""
        seen: dict[str, int] = {}
        rows = []
        for item in items:
            base = "\0sep" if item.separator else item.id
            seen[base] = seen.get(base, 0) + 1
            key = base if seen[base] == 1 else f"{base}#{seen[base]}"
            number = self._numbers.setdefault(key, len(self._numbers) + 1)
            rows.append((number, item))
        shape = lambda r: [(n, i.title, i.enabled, i.checked, i.separator) for n, i in r]  # noqa: E731
        changed = shape(rows) != shape(self._rows)
        self._rows = rows
        if changed:
            self.revision += 1
        return changed

    def known(self, number: int) -> bool:
        return number == 0 or any(n == number for n, _ in self._rows)

    def choice(self, number: int) -> str | None:
        """The item id to act on for a click, or None for a separator, a disabled row or a stranger."""
        for n, item in self._rows:
            if n == number and item.enabled and not item.separator:
                return item.id
        return None

    def props(self, number: int, names: list[str] | tuple[str, ...] = ()) -> dict | None:
        """The properties of one item, limited to `names` when given. None for an unknown number."""
        if number == 0:
            found = {"children-display": "submenu"}
        else:
            item = next((i for n, i in self._rows if n == number), None)
            if item is None:
                return None
            found = {"type": "separator"} if item.separator else {"label": item.title.replace("_", "__")}
            if not item.enabled:
                found["enabled"] = False
            if item.checked is not None:
                found["toggle-type"] = "checkmark"
                found["toggle-state"] = 1 if item.checked else 0
        return {k: v for k, v in found.items() if not names or k in names}

    def layout(self, parent: int, depth: int, names=()) -> tuple[int, tuple] | None:
        """(revision, node) with node = (number, props, [children]); None for an unknown parent."""
        found = self.props(parent, names)
        if found is None:
            return None
        kids = []
        if parent == 0 and depth != 0:
            kids = [(n, self.props(n, names), []) for n, _ in self._rows]
        return self.revision, (parent, found, kids)

    def group(self, numbers: list[int], names=()) -> list[tuple[int, dict]]:
        """Properties for these numbers (all items when empty); unknown numbers are left out."""
        wanted = list(numbers) or [0] + [n for n, _ in self._rows]
        return [(n, p) for n in wanted if (p := self.props(n, names)) is not None]


def _gi():
    from gi.repository import Gio, GLib
    return Gio, GLib


class Tray:
    def __init__(self, connection, *, activate: Callable[[int, int], None], secondary: Callable[[], None],
                 items: Callable[[], list[TrayItem]], chosen: Callable[[str], None],
                 menu_opening: Callable[[], None], hosted: Callable[[bool], None]):
        Gio, GLib = _gi()
        self._conn = connection
        self._activate, self._secondary, self._items = activate, secondary, items
        self._chosen, self._menu_opening, self._hosted_cb = chosen, menu_opening, hosted
        self._status = Status()
        self._reduced = False
        self._dim = False
        self._icons: dict[object, list] = {}
        self._pulse_source = 0
        self._hosted: bool | None = None
        self._owned = self._present = self._registered = False
        self._timer = 0
        self._closed = False
        self._shown = True
        self._model = MenuModel()
        self._model.update(self._items())
        self._name = f"{ITEM_IFACE}-{os.getpid()}-1"
        self._regs = [
            connection.register_object(ITEM_PATH, Gio.DBusNodeInfo.new_for_xml(ITEM_XML).lookup_interface(ITEM_IFACE),
                                       self._item_call, self._item_get, None),
            connection.register_object(MENU_PATH, Gio.DBusNodeInfo.new_for_xml(MENU_XML).lookup_interface(MENU_IFACE),
                                       self._menu_call, self._menu_get, None),
        ]
        self._own = Gio.bus_own_name_on_connection(connection, self._name, Gio.BusNameOwnerFlags.NONE,
                                                   self._name_acquired, lambda *_: None)
        self._watch = Gio.bus_watch_name_on_connection(connection, WATCHER, Gio.BusNameWatcherFlags.NONE,
                                                       self._watcher_appeared, self._watcher_vanished)

    # --- what the owner calls ---

    def set_status(self, status: Status) -> None:
        if status == self._status:
            return
        before = self._ayatana_label()
        self._status = status
        self._icons.clear()
        self._sync_pulse()
        self._icon_changed(tooltip=True)
        if self._ayatana_label() != before:
            self._emit(ITEM_PATH, ITEM_IFACE, "XAyatanaNewLabel", ("(ss)", (self._ayatana_label(), "")))
            self._properties_changed(["XAyatanaLabel"])

    def set_reduced_motion(self, reduced: bool) -> None:
        """With reduced motion the working icon holds one half-bright picture instead of pulsing."""
        if reduced != self._reduced:
            self._reduced = reduced
            self._sync_pulse()
            self._icon_changed()

    def set_shown(self, shown: bool) -> None:
        """Out of sight while GNOME's own button for Harbor is in the same bar."""
        if shown != self._shown:
            self._shown = shown
            self._emit(ITEM_PATH, ITEM_IFACE, "NewStatus", ("(s)", (self._visible(),)))
            self._properties_changed(["Status"])

    def _visible(self) -> str:
        return "Active" if self._shown else "Passive"

    def refresh_menu(self) -> None:
        if self._model.update(self._items()):
            self._emit(MENU_PATH, MENU_IFACE, "LayoutUpdated", ("(ui)", (self._model.revision, 0)))

    def close(self) -> None:
        if self._closed:
            return
        Gio, GLib = _gi()
        self._closed = True
        for source in (self._pulse_source, self._timer):
            if source:
                GLib.source_remove(source)
        self._pulse_source = self._timer = 0
        Gio.bus_unwatch_name(self._watch)
        Gio.bus_unown_name(self._own)
        for reg in self._regs:
            self._conn.unregister_object(reg)
        self._regs = []

    # --- the watcher ---

    def _name_acquired(self, *_args) -> None:
        self._owned = True
        self._register()

    def _watcher_appeared(self, *_args) -> None:
        _Gio, GLib = _gi()
        self._present = True
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0
        self._register()

    def _watcher_vanished(self, *_args) -> None:
        _Gio, GLib = _gi()
        self._present = self._registered = False
        if not self._timer and not self._closed:
            self._timer = GLib.timeout_add_seconds(NO_HOST_SECONDS, self._gave_up)

    def _gave_up(self) -> bool:
        self._timer = 0
        self._set_hosted(False)
        return False

    def _register(self) -> None:
        Gio, GLib = _gi()
        if not (self._owned and self._present) or self._registered or self._closed:
            return
        self._registered = True

        def done(source, result):
            try:
                source.call_finish(result)
            except GLib.Error:
                self._registered = False
                self._set_hosted(False)
                return
            self._set_hosted(True)
            self._emit(ITEM_PATH, ITEM_IFACE, "NewStatus", ("(s)", (self._visible(),)))

        self._conn.call(WATCHER, WATCHER_PATH, WATCHER, "RegisterStatusNotifierItem",
                        GLib.Variant("(s)", (self._name,)), None, Gio.DBusCallFlags.NONE, -1, None, done)

    def _set_hosted(self, value: bool) -> None:
        if value != self._hosted and not self._closed:
            self._hosted = value
            self._hosted_cb(value)

    # --- the icon ---

    def _sync_pulse(self) -> None:
        _Gio, GLib = _gi()
        wanted = self._status.kind == "working" and not self._reduced
        if wanted and not self._pulse_source:
            self._pulse_source = GLib.timeout_add(PULSE_MS, self._pulse)
        elif not wanted and self._pulse_source:
            GLib.source_remove(self._pulse_source)
            self._pulse_source = 0
            self._dim = False

    def _pulse(self) -> bool:
        self._dim = not self._dim
        self._icon_changed()
        return True

    def _pixmaps(self) -> list[tuple[int, int, bytes]]:
        if self._status.kind != "working":
            how: object = False
        elif self._reduced:
            how = trayicon.STILL_ALPHA
        else:
            how = self._dim
        if how not in self._icons:
            self._icons[how] = trayicon.pixmaps(self._status, how)
        return self._icons[how]

    def _icon_changed(self, tooltip: bool = False) -> None:
        self._emit(ITEM_PATH, ITEM_IFACE, "NewIcon", None)
        changed = ["IconPixmap"]
        if tooltip:
            self._emit(ITEM_PATH, ITEM_IFACE, "NewToolTip", None)
            changed.append("ToolTip")
        self._properties_changed(changed)

    def _ayatana_label(self) -> str:
        return str(self._status.due) if self._status.kind == "due" else ""

    def _values(self) -> dict[str, Callable]:
        _Gio, GLib = _gi()
        V = GLib.Variant

        def pixels(found):
            # The bytes as one value: Variant("ay", ...) makes an object for each, on every pulse.
            array = GLib.VariantBuilder.new(GLib.VariantType.new("a(iiay)"))
            for w, h, data in found:
                array.open(GLib.VariantType.new("(iiay)"))
                array.add_value(V("i", w))
                array.add_value(V("i", h))
                array.add_value(GLib.Variant.new_from_bytes(GLib.VariantType.new("ay"), GLib.Bytes.new(data), True))
                array.close()
            return array.end()

        def tooltip():
            text = "" if self._status.kind == "none" and self._status.download is None else self._status.label
            return V("(sa(iiay)ss)", ("", [], "Harbor", text))

        return {
            "Category": lambda: V("s", "ApplicationStatus"), "Id": lambda: V("s", "harbor"),
            "Title": lambda: V("s", "Harbor"), "Status": lambda: V("s", self._visible()),
            "WindowId": lambda: V("i", 0), "IconName": lambda: V("s", ""),
            "IconPixmap": lambda: pixels(self._pixmaps()),
            "OverlayIconName": lambda: V("s", ""), "OverlayIconPixmap": lambda: pixels([]),
            "AttentionIconName": lambda: V("s", ""), "AttentionIconPixmap": lambda: pixels([]),
            "AttentionMovieName": lambda: V("s", ""), "ToolTip": tooltip,
            "ItemIsMenu": lambda: V("b", False), "Menu": lambda: V("o", MENU_PATH),
            "XAyatanaLabel": lambda: V("s", self._ayatana_label()), "XAyatanaLabelGuide": lambda: V("s", ""),
        }

    def _properties_changed(self, names: list[str]) -> None:
        _Gio, GLib = _gi()
        values = self._values()
        changed = {n: values[n]() for n in names}
        self._emit(ITEM_PATH, PROPS_IFACE, "PropertiesChanged",
                   ("(sa{sv}as)", (ITEM_IFACE, changed, [])))

    def _emit(self, path: str, iface: str, signal: str, typed) -> None:
        _Gio, GLib = _gi()
        if self._closed:
            return
        params = None if typed is None else GLib.Variant(*typed)
        try:
            self._conn.emit_signal(None, path, iface, signal, params)
        except GLib.Error:
            pass

    # --- the item object ---

    def _item_get(self, _conn, _sender, _path, _iface, name):
        make = self._values().get(name)
        return make() if make else None

    def _item_call(self, _conn, _sender, _path, _iface, method, params, invocation):
        _Gio, GLib = _gi()
        try:
            if method == "Activate":
                self._activate(*params.unpack())
            elif method == "SecondaryActivate":
                self._secondary()
            elif method not in ("ContextMenu", "Scroll"):
                invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", "No such method")
                return
            invocation.return_value(None)
        except Exception:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.Failed", "Failed")

    # --- the menu object ---

    def _menu_get(self, _conn, _sender, _path, _iface, name):
        _Gio, GLib = _gi()
        found = {"Version": ("u", 3), "TextDirection": ("s", "ltr"), "Status": ("s", "normal"),
                 "IconThemePath": ("as", [])}.get(name)
        return GLib.Variant(*found) if found else None

    def _menu_call(self, _conn, _sender, _path, _iface, method, params, invocation):
        _Gio, GLib = _gi()
        try:
            reply = self._menu_reply(method, params.unpack())
        except _BadArgument:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.InvalidArgs", "No such menu item")
            return
        except KeyError:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", "No such method")
            return
        except Exception:
            invocation.return_dbus_error("org.freedesktop.DBus.Error.Failed", "Failed")
            return
        invocation.return_value(None if reply is None else GLib.Variant(*reply))

    def _menu_reply(self, method: str, args: tuple):
        """(type string, value) for the reply, or None when the method has no output."""
        _Gio, GLib = _gi()
        model = self._model
        if method == "GetLayout":
            found = model.layout(args[0], args[1], args[2])
            if found is None:
                raise _BadArgument
            return "(u(ia{sv}av))", (found[0], _node(found[1]))
        if method == "GetGroupProperties":
            return "(a(ia{sv}))", ([(n, _props(p)) for n, p in model.group(args[0], args[1])],)
        if method == "GetProperty":
            found = model.props(args[0], [args[1]])
            if not found:
                raise _BadArgument
            return "(v)", (GLib.Variant(PROP_TYPES[args[1]], found[args[1]]),)
        if method == "Event":
            self._event(*args[:2])
            return None
        if method == "EventGroup":
            missing = [i for i, event, _data, _ts in args[0] if not model.known(i)]
            for i, event, _data, _ts in args[0]:
                self._event(i, event)
            return "(ai)", (missing,)
        if method == "AboutToShow":
            return "(b)", (self._about_to_show(args[0]),)
        if method == "AboutToShowGroup":
            missing = [i for i in args[0] if not model.known(i)]
            updates = [i for i in args[0] if i not in missing and self._about_to_show(i)]
            return "(aiai)", (updates, missing)
        raise KeyError(method)

    def _event(self, number: int, event: str) -> None:
        if event == "clicked":
            key = self._model.choice(number)
            if key is not None:
                self._chosen(key)

    def _about_to_show(self, number: int) -> bool:
        if number != 0:
            return False
        self._menu_opening()
        changed = self._model.update(self._items())
        if changed:
            self._emit(MENU_PATH, MENU_IFACE, "LayoutUpdated", ("(ui)", (self._model.revision, 0)))
        return changed


class _BadArgument(Exception):
    pass


def _props(props: dict):
    _Gio, GLib = _gi()
    return {k: GLib.Variant(PROP_TYPES[k], v) for k, v in props.items()}


def _node(node: tuple) -> tuple:
    """A layout node as the plain tuple for `(ia{sv}av)`; children are boxed as variants."""
    _Gio, GLib = _gi()
    number, props, kids = node
    return number, _props(props), [GLib.Variant("(ia{sv}av)", _node(k)) for k in kids]
