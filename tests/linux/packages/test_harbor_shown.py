"""harbor_shown.py: a screen that only looks busy is not Harbor's window."""
from __future__ import annotations

import pytest

from tests.linux.packages import harbor_shown
from tests.linux.packages.harbor_shown import Picture

WIDTH, HEIGHT = 700, 500


def _screen(*areas, channels=3):
    """A blue screen with areas of (left, top, right, bottom, busy or a colour) painted on it."""
    rows = [bytearray(bytes((0, 60, 130, 255)[:channels]) * WIDTH) for _ in range(HEIGHT)]
    for left, top, right, bottom, paint in areas:
        for y in range(top, bottom):
            for x in range(left, right):
                colour = (x % 250, y % 250, 90) if paint == "busy" else paint
                rows[y][x * channels:x * channels + 3] = bytes(colour)
    return Picture(WIDTH, HEIGHT, channels, WIDTH * channels, bytes(b"".join(rows)))


BLACK = (0, 0, 0)
WINDOW = (30, 50, 670, 350)


@pytest.mark.parametrize("channels", [3, 4])
def test_a_window_with_something_in_it_passes(channels):
    assert harbor_shown.problem(_screen(channels=channels), _screen((*WINDOW, "busy"), channels=channels)) is None


@pytest.mark.parametrize("what, areas", [
    ("nothing appeared", []),
    ("nothing appeared", [(0, 0, 700, 30, "busy")]),                                # only the desktop's top bar
    ("too little", [(250, 34, 450, 36, BLACK)]),                                    # the card closed, its edge left
    ("upper half", [(*WINDOW, BLACK)]),
    ("upper half", [(*WINDOW, BLACK), (30, 50, 670, 75, "busy")]),                  # a title bar over nothing
    ("lower half", [(*WINDOW, BLACK), (30, 50, 670, 195, "busy")])])
def test_an_empty_screen_or_a_blank_window_fails(what, areas):
    assert what in harbor_shown.problem(_screen(), _screen(*areas))


def test_the_short_search_page_passes():
    """As openSUSE showed it: 640 by 156 from 8 pixels down, a field and one line of text, so 130 rows below the top bar."""
    page = [(30, 8, 670, 164, BLACK), (46, 56, 646, 82, "busy"), (46, 100, 646, 132, "busy")]
    assert harbor_shown.problem(_screen(), _screen(*page)) is None
    assert "upper half" in harbor_shown.problem(_screen(), _screen(*page[:1], page[2]))


def test_a_busy_wallpaper_does_not_stand_in_for_the_window():
    wallpaper = (0, 0, 700, 500, "busy")
    assert "nothing appeared" in harbor_shown.problem(_screen(wallpaper), _screen(wallpaper))
    assert "blank" in harbor_shown.problem(_screen(wallpaper), _screen(wallpaper, (*WINDOW, BLACK)))


def test_pictures_of_two_screens_are_refused():
    assert "same screen" in harbor_shown.problem(_screen(), _screen()._replace(width=10))


def test_a_picture_is_read_whole_or_not_at_all():
    picture = harbor_shown.read_ppm(b"P6\n2 1\n255\n\n\x01\x02\x03\x04\x05")      # the first colour looks like a space
    assert (picture.width, picture.height, picture.data) == (2, 1, b"\n\x01\x02\x03\x04\x05")
    for broken in (b"", b"P6\n2 1\n65535\n" + bytes(12), b"P6\n2 1\n255\n" + bytes(5)):
        with pytest.raises(ValueError):
            harbor_shown.read_ppm(broken)
