"""The window backends against a real headless sway and a real X server with openbox."""
from __future__ import annotations

import os

import pytest

from service.linux.desktop import windows
from service.linux.desktop.windows import sway as sway_backend
from service.linux.desktop.windows import x11 as x11_backend
from tests.linux.desktop.fakes import session
from tests.linux.harness import Child, need, wait_for


@pytest.fixture
def children(tmp_path):
    started: list[Child] = []
    yield started
    for child in started:
        child.stop()


def start(children, tmp_path, env, *argv):
    child = Child(argv, log=tmp_path / f"{len(children)}.log", env={**os.environ, **env})
    children.append(child)
    return child


def find(backend, app_id):
    return next((w for w in backend.list() if w.app_id == app_id), None)


def until(what, check, timeout=15.0):
    try:
        return wait_for(check, what, timeout=timeout)
    except RuntimeError as error:
        raise AssertionError(f"{error}\nwindows now: {windows.backend().list()}") from None


def exercise(backend, app_id, *, width, size_slack):
    """The same walk on either screen: list, tile, full screen, minimize, close."""
    window = until("the window to be listed", lambda: find(backend, app_id))
    assert window.visible and not window.minimized and window.width > 0 and window.height > 0

    backend.act(window, "left")
    left = until("a left half", lambda: (w := find(backend, app_id)) and w.x < size_slack
                 and abs(w.width - width) <= size_slack and w)
    backend.act(left, "right")
    right = until("a right half", lambda: (w := find(backend, app_id)) and w.x > width // 2 and w)
    assert abs((right.x + right.width) - 2 * width) <= 2 * size_slack

    backend.act(right, "fullscreen")
    full = until("full screen", lambda: (w := find(backend, app_id)) and w.fullscreen and w)
    assert full.width >= 2 * width - size_slack
    backend.act(full, "exit_fullscreen")
    until("the end of full screen", lambda: (w := find(backend, app_id)) and not w.fullscreen)

    backend.act(find(backend, app_id), "minimize")
    gone = until("minimized", lambda: (w := find(backend, app_id)) and w.minimized and w)
    assert not gone.visible
    backend.focus(gone)
    back = until("shown again", lambda: (w := find(backend, app_id)) and not w.minimized and w)
    assert back.visible

    backend.act(back, "close")
    until("the window to close", lambda: find(backend, app_id) is None)


def test_sway_windows_end_to_end(sway, monkeypatch, tmp_path, children):
    need("foot")
    for key, value in sway.env.items():
        monkeypatch.setenv(key, value)
    backend = sway_backend.probe(session("sway"))
    assert isinstance(backend, sway_backend.Sway), backend
    start(children, tmp_path, sway.env, "foot", "--app-id", "harbor-live-a", "--title",
          "live a", "sleep", "600")
    until("the first window", lambda: find(backend, "harbor-live-a"))     # so the second is newer
    start(children, tmp_path, sway.env, "foot", "--app-id", "harbor-live-b", "--title",
          "live b", "sleep", "600")
    until("both windows", lambda: find(backend, "harbor-live-a") and find(backend, "harbor-live-b"))
    # The one started last has the focus, so it is listed first among the two.
    ids = [w.app_id for w in backend.list()]
    assert ids.index("harbor-live-b") < ids.index("harbor-live-a")
    exercise(backend, "harbor-live-a", width=720, size_slack=8)


def test_x11_windows_end_to_end(x11, monkeypatch, tmp_path, children):
    need("xterm")
    for key, value in x11.env.items():
        monkeypatch.setenv(key, value)
    backend = x11_backend.probe(session("", wayland=False))
    assert isinstance(backend, x11_backend.X11), backend
    start(children, tmp_path, x11.env, "xterm", "-class", "harbor-live", "-T", "live",
          "-e", "sleep", "600")
    window = until("the window", lambda: find(backend, "harbor-live"))
    assert window.title == "live" and window.pid > 0

    picture = tmp_path / "window.png"
    x11_backend.grab(window.id, str(picture))
    assert picture.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    screen = tmp_path / "screen.png"
    x11_backend.grab("root", str(screen))
    assert screen.stat().st_size > 100
    with pytest.raises(windows.WindowError):
        x11_backend.grab("root", str(screen))        # never over a file that exists

    exercise(backend, "harbor-live", width=720, size_slack=40)
