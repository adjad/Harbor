"""How tall a page asks to be, with real GTK (system Python, live job only)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

LINUX = Path(__file__).resolve().parents[3] / "linux"
PROGRAM = """
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk
assert Gtk.init_check(), "no display"
from harbor_shell.kit import widgets as kit
from harbor_shell.pages.settings.layout import Body, Wrap

UP = Gtk.Orientation.VERTICAL
for width in (240, 420, 640):
    content, chips = kit.vbox(spacing=10), Wrap()
    for number in range(14):
        chips.append(Gtk.Label(label=f"Choice {number}"))
    kit.pack(content, kit.label("Some words that go on for long enough to wrap. " * 6), chips)
    body = Body(kit.scroll(content), content)
    least, natural = body.measure(UP, width)[:2]
    wanted = content.measure(UP, width)[1]
    assert natural == wanted > 40, (width, natural, wanted)
    assert least < wanted, (width, least, wanted)          # it can still be shorter, and scroll
"""


def test_a_page_is_as_tall_as_its_wrapped_content(x11):
    path = os.pathsep.join([str(LINUX), *filter(None, [os.environ.get("PYTHONPATH")])])
    done = subprocess.run([sys.executable, "-c", PROGRAM], env={**os.environ, **x11.env, "PYTHONPATH": path},
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-1500:]
