"""A picture of KWin's whole screen, taken by KWin itself, for a KWin that draws on no other screen.

    KWin must run with KWIN_SCREENSHOT_NO_PERMISSION_CHECKS=1.   /usr/bin/python3 kwin_shot.py OUT.ppm"""
import os
import sys
import threading

import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib

reading, writing = os.pipe()
parts = []


def read():
    while part := os.read(reading, 1 << 20):
        parts.append(part)


thread = threading.Thread(target=read, daemon=True)
thread.start()
fds = Gio.UnixFDList.new_from_array([writing])      # takes this end over
bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
reply, _fds = bus.call_with_unix_fd_list_sync(
    "org.kde.KWin.ScreenShot2", "/org/kde/KWin/ScreenShot2", "org.kde.KWin.ScreenShot2", "CaptureWorkspace",
    GLib.Variant("(a{sv}h)", ({}, 0)), GLib.VariantType("(a{sv})"), Gio.DBusCallFlags.NONE, 15000, fds, None)
about = reply.unpack()[0]
del fds
thread.join(15)
data, width, height, stride = b"".join(parts), about["width"], about["height"], about["stride"]
print(about, len(data), file=sys.stderr)
# QImage's 4, 5 and 6 are 32 bits a pixel: blue, green, red and the rest.
assert about["type"] == "raw" and about["format"] in (4, 5, 6) and len(data) >= stride * height, about
with open(sys.argv[1], "wb") as out:
    out.write(b"P6\n%d %d\n255\n" % (width, height))
    for y in range(height):
        row, line = data[y * stride:y * stride + width * 4], bytearray(width * 3)
        line[0::3], line[1::3], line[2::3] = row[2::4], row[1::4], row[0::4]
        out.write(line)
