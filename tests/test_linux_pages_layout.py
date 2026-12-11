"""How tall a page asks to be, with real GTK. Runs where there is a display (linux-shell.yml)."""
import sys
from pathlib import Path

import pytest

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

if not Gtk.init_check():
    pytest.skip("no display", allow_module_level=True)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))
from harbor_shell.kit import widgets as kit  # noqa: E402
from harbor_shell.pages.settings.layout import Body, Wrap  # noqa: E402

VERTICAL = Gtk.Orientation.VERTICAL


@pytest.mark.parametrize("width", [240, 420, 640])
def test_a_page_is_as_tall_as_its_wrapped_content(width):
    content = kit.vbox(spacing=10)
    chips = Wrap()
    for number in range(14):
        chips.append(Gtk.Label(label=f"Choice {number}"))
    kit.pack(content, kit.label("Some words that go on for long enough to wrap. " * 6), chips)
    body = Body(kit.scroll(content), content)
    wanted = content.measure(VERTICAL, width)[1]
    assert body.measure(VERTICAL, width)[1] == wanted > 40
    assert body.measure(VERTICAL, width)[0] < wanted            # it can still be shorter, and scroll
