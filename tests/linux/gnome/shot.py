"""Saves the GNOME Shell screen to a file: shot.py PATH. The shell takes pictures only for the
programs it knows by bus name, so this takes one of those names for a moment."""
import sys

from gi.repository import Gio, GLib

bus = Gio.bus_get_sync(Gio.BusType.SESSION)
loop = GLib.MainLoop()
Gio.bus_own_name_on_connection(bus, "org.gnome.Screenshot", Gio.BusNameOwnerFlags.NONE, lambda *_: loop.quit(),
                               lambda *_: sys.exit("another program holds the name"))
loop.run()
print(bus.call_sync("org.gnome.Shell.Screenshot", "/org/gnome/Shell/Screenshot", "org.gnome.Shell.Screenshot",
                    "Screenshot", GLib.Variant("(bbs)", (False, False, sys.argv[1])), None, 0, 8000, None).unpack())
