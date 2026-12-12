"""`harbor doctor` on a Python that has GTK 4 and libadwaita: the window's row says so."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "linux" / "doctor"))

from harbor_doctor import checks  # noqa: E402


def test_the_window_is_found_when_gtk_is_installed():
    (row,) = checks.window({"WAYLAND_DISPLAY": "wayland-9", "XDG_CURRENT_DESKTOP": "GNOME"})
    assert (row.state, row.text) == ("ok", "Opens on this desktop (GNOME, Wayland).")


def test_pygobjects_cairo_bridge_is_there_with_gtk():
    import gi
    gi.require_foreign("cairo")


def test_without_a_screen_it_is_limited_not_missing():
    (row,) = checks.window({})
    assert row.state == "limited"
