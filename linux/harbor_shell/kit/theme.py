"""Applies the tokens to GTK and follows the settings they depend on.

The text size comes from Harbor's own setting times the desktop's text scaling. Contrast and
reduced motion come from the desktop: the Settings portal where it has the keys, otherwise
GTK's own settings.
"""
from __future__ import annotations

from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from . import tokens  # noqa: E402

PORTAL = ("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop",
          "org.freedesktop.portal.Settings")
APPEARANCE = "org.freedesktop.appearance"


class Theme:
    """The one live theme. Use the module's `current()` and `install()`."""

    def __init__(self) -> None:
        self.tokens = tokens.Tokens()
        self.text_size = 1.0
        self._contrast = False
        self._reduced: bool | None = None
        self._extra: dict[str, Callable[[tokens.Tokens], str]] = {}
        self._listeners: list[Callable[[], None]] = []
        self._provider: Gtk.CssProvider | None = None
        self._portal: Gio.DBusProxy | None = None

    def install(self, display: Gdk.Display | None = None, *, portal: bool = True, bus: Any = None) -> None:
        """`bus` is a connection of this module's own to ask the portal on; the shared one if None."""
        display = display or Gdk.Display.get_default()
        if display is None:
            raise RuntimeError("no display to draw on")
        if self._provider is None:
            self._provider = Gtk.CssProvider()
            self._provider.connect("parsing-error", self._css_error)
            Gtk.StyleContext.add_provider_for_display(
                display, self._provider, Gtk.STYLE_PROVIDER_PRIORITY_USER - 1)
            settings = Gtk.Settings.get_for_display(display)
            settings.set_property("gtk-application-prefer-dark-theme", True)
            # Otherwise an answer that takes the keyboard focus shows as selected.
            settings.set_property("gtk-label-select-on-focus", False)
            for name in ("gtk-xft-dpi", "gtk-enable-animations"):
                settings.connect(f"notify::{name}", lambda *_: self.refresh())
            if portal:
                self._watch_portal(bus)
        self.refresh()

    css_errors: list[str] = []

    def _css_error(self, _provider, section, error) -> None:
        where = section.get_start_location()
        self.css_errors.append(f"line {where.lines + 1}: {error.message}")

    def refresh(self) -> None:
        if self._provider is None:
            return
        settings = Gtk.Settings.get_default()
        dpi = settings.get_property("gtk-xft-dpi")
        desktop = dpi / 1024 / 96 if dpi and dpi > 0 else 1.0
        reduced = self._reduced
        if reduced is None:
            reduced = not settings.get_property("gtk-enable-animations")
        wanted = tokens.Tokens(scale=min(max(self.text_size * desktop, 0.8), 2.0),
                               contrast=self._contrast, reduced_motion=bool(reduced))
        self.tokens = wanted
        sheet = tokens.css(wanted) + "\n".join(make(wanted) for make in self._extra.values())
        self._provider.load_from_data(sheet, -1) if Gtk.get_minor_version() < 12 \
            else self._provider.load_from_string(sheet)
        for fn in list(self._listeners):
            fn()

    def set(self, *, text_size: float | None = None, contrast: bool | None = None,
            reduced_motion: bool | None = None) -> None:
        if text_size is not None:
            self.text_size = min(max(text_size, 1.0), 1.3)
        if contrast is not None:
            self._contrast = contrast
        if reduced_motion is not None:
            self._reduced = reduced_motion
        self.refresh()

    def add_css(self, key: str, css_for: Callable[[tokens.Tokens], str]) -> None:
        """A page's own CSS. Prefix its classes with the page id."""
        self._extra[key] = css_for
        self.refresh()

    def on_change(self, fn: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(fn)
        return lambda: self._listeners.remove(fn) if fn in self._listeners else None

    # The portal answers later, and may not exist; GTK's settings hold until it does.
    def _watch_portal(self, bus: Any) -> None:
        def ready(_source, result):
            try:
                self._portal = Gio.DBusProxy.new_for_bus_finish(result) if bus is None \
                    else Gio.DBusProxy.new_finish(result)
            except GLib.Error:
                return
            self._portal.connect("g-signal", self._portal_signal)
            for key in ("contrast", "reduced-motion"):
                self._portal.call("ReadOne", GLib.Variant("(ss)", (APPEARANCE, key)),
                                  Gio.DBusCallFlags.NONE, 2000, None, self._portal_read, key)

        flags = Gio.DBusProxyFlags.DO_NOT_LOAD_PROPERTIES | Gio.DBusProxyFlags.DO_NOT_AUTO_START_AT_CONSTRUCTION
        if bus is None:
            Gio.DBusProxy.new_for_bus(Gio.BusType.SESSION, flags, None, *PORTAL, None, ready)
        else:
            Gio.DBusProxy.new(bus, flags, None, *PORTAL, None, ready)

    def _portal_read(self, proxy, result, key) -> None:
        try:
            value = proxy.call_finish(result).unpack()[0]
        except GLib.Error:
            return          # an older portal without this key
        self._portal_value(key, value)

    def _portal_signal(self, _proxy, _sender, signal, args) -> None:
        if signal == "SettingChanged":
            namespace, key, value = args.unpack()
            if namespace == APPEARANCE:
                self._portal_value(key, value)

    def _portal_value(self, key: str, value) -> None:
        if key == "contrast":
            self.set(contrast=value == 1)
        elif key == "reduced-motion":
            # 0 is "no preference": then GTK's own animation setting decides.
            self._reduced = True if value == 1 else None
            self.refresh()


_theme = Theme()


def current() -> tokens.Tokens:
    return _theme.tokens


def install(display: Gdk.Display | None = None, *, portal: bool = True, bus: Any = None) -> Theme:
    _theme.install(display, portal=portal, bus=bus)
    return _theme


def add_css(key: str, css_for: Callable[[tokens.Tokens], str]) -> None:
    _theme.add_css(key, css_for)


def on_change(fn: Callable[[], None]) -> Callable[[], None]:
    return _theme.on_change(fn)


def theme() -> Theme:
    return _theme
