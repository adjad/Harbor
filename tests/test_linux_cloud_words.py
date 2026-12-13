"""What Harbor says a cloud model gets while its window is closed (logic/cloud_words.py): closing the
window doesn't stop it, quitting from the tray does until Harbor starts again, and turning off Everything
stops it once Harbor restarts. tests/test_linux_quit_stops_background.py shows the quitting part."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "linux"))

from harbor_shell.logic.cloud_words import in_background  # noqa: E402


def test_it_says_what_stops_the_background_work_and_what_doesnt():
    words = in_background("Example Cloud")
    assert "Closing the window doesn't stop it; quitting Harbor from its tray icon does, until Harbor starts again." \
        in words
    assert "To stop it, turn off Everything in Settings › Models and restart Harbor." in words
    assert "nobody has shown" not in words


def test_it_names_the_provider_and_no_other_computer():
    words = in_background("Example Cloud")
    assert words.count("Example Cloud") == 2
    for mac in ("notch", "Mac", "System Settings", "menu bar"):
        assert mac not in words
