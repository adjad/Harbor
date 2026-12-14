"""The card telling the service where its recording sign can be seen (POST /voice/sign)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "linux"))

from harbor_shell.card.sign import PATH, Sign  # noqa: E402


@pytest.fixture
def sign():
    posts, kept = [], []
    made = Sign(lambda path, body: posts.append((path, body)), kept.append)
    made.posts, made.kept = posts, kept
    return made


def bodies(sign):
    assert all(path == PATH == "/voice/sign" for path, _ in sign.posts)
    return [body for _, body in sign.posts]


def test_nothing_is_said_before_the_stream_is_open(sign):
    sign.set_tray(True)
    sign.set_card(True)
    sign.set_recording(True)
    sign.hello()
    assert sign.posts == []
    sign.connected()
    assert bodies(sign) == [{"tray": True, "card": True}]


def test_it_is_said_on_each_change_and_only_on_a_change(sign):
    sign.connected()
    sign.set_card(True)
    sign.set_card(True)
    sign.set_tray(True)
    sign.set_card(False)
    sign.set_tray(False)
    sign.set_recording(True)
    assert bodies(sign) == [{"tray": False, "card": False}, {"tray": False, "card": True},
                            {"tray": True, "card": True}, {"tray": True, "card": False},
                            {"tray": False, "card": False}]


def test_it_is_said_again_on_every_reconnect_and_after_the_hello_that_comes_before_the_subscribe(sign):
    sign.set_tray(True)
    sign.connected()
    sign.hello()
    sign.down()
    sign.set_card(True)         # while the stream is gone: the service would forget it anyway
    sign.connected()
    sign.hello()
    assert bodies(sign) == [{"tray": True, "card": False}] * 2 + [{"tray": True, "card": True}] * 2


def test_with_no_tray_host_it_says_so_and_the_card_is_kept_open_only_while_something_records(sign):
    sign.connected()
    sign.set_card(True)
    assert sign.kept == []
    sign.set_recording(True)
    assert sign.kept == [True] and bodies(sign)[-1] == {"tray": False, "card": True}
    sign.set_card(False)        # the person closed it anyway: the service hears that nothing shows it
    assert bodies(sign)[-1] == {"tray": False, "card": False} and sign.kept == [True]
    sign.set_recording(False)
    assert sign.kept == [True, False]


def test_a_tray_host_that_comes_lets_the_card_go_and_one_that_leaves_keeps_it_again(sign):
    sign.connected()
    sign.set_recording(True)
    sign.set_tray(True)
    sign.set_tray(False)
    sign.set_recording(False)
    assert sign.kept == [True, False, True, False]
    assert bodies(sign) == [{"tray": False, "card": False}, {"tray": True, "card": False},
                            {"tray": False, "card": False}]


def test_with_a_tray_host_the_card_is_never_held_for_a_recording(sign):
    sign.set_tray(True)
    sign.set_recording(True)
    sign.set_recording(False)
    assert sign.kept == []


def test_values_are_always_plain_bools(sign):
    sign.connected()
    sign.set_tray(1)
    sign.set_card("yes")
    for body in bodies(sign):
        assert set(body) == {"tray", "card"} and all(type(v) is bool for v in body.values())
