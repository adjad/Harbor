"""Writes down what a screen reader is told to say, one line each. Another process, as one is.

    python3 hear.py FILE

Writes "ready" first. Runs until it is stopped."""
import json
import sys

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi, GLib  # noqa: E402

out = open(sys.argv[1], "a", encoding="utf-8")


def heard(event) -> None:
    words = event.any_data
    print(json.dumps(words if isinstance(words, str) else str(words)), file=out, flush=True)


Atspi.init()
listener = Atspi.EventListener.new(heard)
if not listener.register("object:announcement"):
    sys.exit("this bus has no announcements")
print(json.dumps("ready"), file=out, flush=True)
GLib.MainLoop().run()
