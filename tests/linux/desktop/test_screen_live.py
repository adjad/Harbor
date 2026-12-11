"""Screenshots, Look, the clipboard and the registry probe against a real headless sway and
an Xvfb with openbox. They need a Linux machine with the programs; elsewhere they skip."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from service.linux.desktop import clipboard, screen, wayland_globals
from service.linux.desktop import session as sessions
from tests.linux.harness import need

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="needs a Linux desktop session")

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def keep(path: str | Path, name: str) -> None:
    """Also leave the picture where CI uploads pictures from."""
    target = os.environ.get("LINUX_SHOTS")
    if target:
        Path(target).mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, Path(target) / f"{name}.png")


def inside(monkeypatch, display, tmp_path):
    """Make this process see `display` as its desktop, with a runtime folder of its own where
    the display has none."""
    for key, value in display.env.items():
        monkeypatch.setenv(key, value)
    if "XDG_RUNTIME_DIR" not in display.env:
        run = Path(tempfile.mkdtemp(prefix="hr"))
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
        return run
    return Path(display.env["XDG_RUNTIME_DIR"])


@pytest.fixture
def wayland(sway, monkeypatch, tmp_path):
    need("grim", "wl-copy", "wl-paste")
    inside(monkeypatch, sway, tmp_path)
    monkeypatch.setattr(clipboard, "READ_ASKS", True)
    return sway


@pytest.fixture
def xorg(x11, monkeypatch, tmp_path):
    run = inside(monkeypatch, x11, tmp_path)
    monkeypatch.setattr(clipboard, "READ_ASKS", True)
    yield x11
    shutil.rmtree(run, ignore_errors=True)


def test_sway_offers_the_protocols_the_probe_looks_for(wayland):
    found = wayland_globals.names()
    assert "wl_compositor" in found
    assert found & {"zwlr_screencopy_manager_v1", "ext_image_copy_capture_manager_v1"}
    assert found & {"zwlr_data_control_manager_v1", "ext_data_control_manager_v1"}


def test_sway_screenshot_is_a_real_png_and_the_private_copy_is_gone(wayland, tmp_path):
    out = tmp_path / "shot.png"
    said = screen.capture("screen", str(out))
    assert said.startswith("Saved shot.png to "), said
    assert out.read_bytes().startswith(PNG_SIGNATURE) and out.stat().st_size > 1000
    assert list(sessions.private_dir().glob("capture-*")) == []
    keep(out, "desktop-screen-grim")
    assert screen.capture("screen", str(out)).startswith("(There is already a file")


def test_sway_look_keeps_a_picture_and_discard_removes_it(wayland):
    got = screen.look("screen")
    assert got.blocked == "" and got.label == "Screen", got
    assert Path(got.image).read_bytes().startswith(PNG_SIGNATURE)
    keep(got.image, "desktop-look-grim")
    assert screen.discard(got.image) and not Path(got.image).exists()


def test_sway_clipboard_round_trip_and_an_image_is_not_text(wayland, tmp_path):
    text = "harbor clipboard $(not run) `nor this` 'quoted' \"double\"\nsecond line"
    assert clipboard.available() == {"clipboard_read": "", "clipboard_write": ""}
    assert clipboard.write(text) == f"copied {len(text)} chars to the clipboard"
    assert clipboard.read() == text
    import subprocess
    picture = tmp_path / "pic.png"
    out = Path(wayland.screenshot("desktop-clipboard-image"))
    picture.write_bytes(out.read_bytes())
    with open(picture, "rb") as source:
        subprocess.run(["wl-copy", "--type", "image/png"], stdin=source, check=True, timeout=10,
                       env={**os.environ, **wayland.env})
    assert clipboard.read() == "(The clipboard holds an image, not text.)"


def test_x11_screenshot_and_look_through_the_helper(xorg, tmp_path):
    out = tmp_path / "x.png"
    said = screen.capture("screen", str(out))
    assert said.startswith("Saved x.png to "), said
    assert out.read_bytes().startswith(PNG_SIGNATURE)
    keep(out, "desktop-screen-x11")
    got = screen.look("screen")
    assert got.blocked == "" and got.label == "Screen", got
    assert screen.discard(got.image)


def test_x11_clipboard_round_trip_with_xclip(xorg):
    need("xclip")
    text = "x11 clipboard $(not run) 'quoted'\nsecond line"
    assert clipboard.write(text) == f"copied {len(text)} chars to the clipboard"
    assert clipboard.read() == text
