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
# QImage's formats with 32 bits a pixel: 4 to 6 are blue, green, red and the rest, 16 to 18 begin with red.
assert about["type"] == "raw" and about["format"] in (4, 5, 6, 16, 17, 18) and len(data) >= stride * height, about
red, blue = (0, 2) if about["format"] >= 16 else (2, 0)
with open(sys.argv[1], "wb") as out:
    out.write(b"P6\n%d %d\n255\n" % (width, height))
    for y in range(height):
        row, line = data[y * stride:y * stride + width * 4], bytearray(width * 3)
        line[0::3], line[1::3], line[2::3] = row[red::4], row[1::4], row[blue::4]
        out.write(line)
