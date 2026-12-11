"""The accessibility reader against a real GTK window. Run by /usr/bin/python3 (it needs
`gi`) under Xvfb with a session bus and at-spi2-core: see .github/workflows/linux-build.yml."""
from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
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


@pytest.mark.skipif(not os.environ.get("DISPLAY") or not os.environ.get("DBUS_SESSION_BUS_ADDRESS"),
                    reason="needs an X display and a session bus")
def test_a_real_window_is_read_and_a_passage_selected():
    app = subprocess.Popen([sys.executable, "-c", APP],
                           env={**os.environ, "GTK_MODULES": "gail:atk-bridge", "NO_AT_BRIDGE": "0"})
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
