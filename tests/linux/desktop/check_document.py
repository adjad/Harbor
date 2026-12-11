"""The accessibility reader against a real GTK window. Run by /usr/bin/python3 (it needs
`gi`) in the live job only (tests/linux/README.md)."""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "linux"))
from harbor_shell.desktop import document  # noqa: E402

PASSAGE = "The boiler inspection is due every spring and the form lives in the blue folder."
APP = textwrap.dedent(f'''
    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk
    window = Gtk.Window(title="Harbor test notes")
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    view, secret = Gtk.TextView(), Gtk.Entry(visibility=False, text="invented-secret")
    view.get_buffer().set_text("{PASSAGE}")
    box.add(view); box.add(secret); window.add(box)
    window.show_all(); window.present()
    Gtk.main()
''')


def test_a_real_window_is_read_and_a_passage_selected(x11, session_bus, monkeypatch):
    for key, value in x11.env.items():
        monkeypatch.setenv(key, value)
    app = subprocess.Popen([sys.executable, "-c", APP], env={**os.environ, "NO_AT_BRIDGE": "0"})
    try:
        target, deadline = document.Target(), time.monotonic() + 20
        while target.title != "Harbor test notes" and time.monotonic() < deadline:
            assert app.poll() is None, "the test window closed"
            time.sleep(0.25)
            target = document.active_window(1.0)
        assert target.title == "Harbor test notes", target.reason
        reader = document.Reader(target, timeout=5)
        while not reader.step(1.0):
            pass
        page = reader.page
        assert PASSAGE in page.text and "invented-secret" not in page.text
        assert page.reveal(page.text.index("blue folder"), len("blue folder"))
    finally:
        app.terminate()
        app.wait(10)
