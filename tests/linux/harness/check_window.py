"""A GTK 4 window opens on both headless screens (system Python, live job only)."""
from __future__ import annotations

import os
import subprocess
import time

PROGRAM = """
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk
def up(app):
    window = Adw.ApplicationWindow(application=app, title="Harness", default_width=600, default_height=300)
    window.set_content(Gtk.Label(label="A window from the test harness"))
    window.connect("map", lambda *_: print("mapped", flush=True))
    window.present()
app = Adw.Application(application_id="test.harness.Window")
app.connect("activate", up)
app.run()
"""


def test_a_window_opens(screen, session_bus):
    env = {**os.environ, **screen.env, **session_bus.env}
    child = subprocess.Popen(["/usr/bin/python3", "-c", PROGRAM], env=env, text=True,
                             stdout=subprocess.PIPE)
    try:
        assert child.stdout.readline().strip() == "mapped"
        time.sleep(1)
        picture = screen.screenshot(f"harness-window-{screen.kind}")
        assert picture.stat().st_size > 2000
    finally:
        child.kill()
        child.wait()
