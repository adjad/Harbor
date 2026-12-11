"""A picture of KWin's whole screen: KWin sends raw pixels down a pipe, cairo writes the PNG.

    KWIN_SCREENSHOT_NO_PERMISSION_CHECKS=1 in KWin's own environment;  shot_kwin.py OUT.png
"""
import os
import sys
import threading

import cairo
from gi.repository import Gio, GLib

bus = Gio.bus_get_sync(Gio.BusType.SESSION)
reading, writing = os.pipe()
pixels = bytearray()


def drain():
    while chunk := os.read(reading, 1 << 20):
        pixels.extend(chunk)


reader = threading.Thread(target=drain)
reader.start()
pipes = Gio.UnixFDList.new_from_array([writing])        # owns `writing` from here
try:
    answer, _ = bus.call_with_unix_fd_list_sync(
        "org.kde.KWin", "/org/kde/KWin/ScreenShot2", "org.kde.KWin.ScreenShot2", "CaptureActiveScreen",
        GLib.Variant("(a{sv}h)", ({"include-cursor": GLib.Variant("b", False)}, 0)),
        GLib.VariantType("(a{sv})"), Gio.DBusCallFlags.NONE, 20000, pipes, None)
finally:
    del pipes
    reader.join(20)
about = answer.unpack()[0]
surface = cairo.ImageSurface.create_for_data(pixels, cairo.FORMAT_ARGB32, about["width"], about["height"],
                                             about["stride"])
surface.write_to_png(sys.argv[1])
