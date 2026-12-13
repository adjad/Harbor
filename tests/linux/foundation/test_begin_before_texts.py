"""send_message begins before the phone is given the text (test_begin_before_write.py names
this test in COVERED). Its own file, because connect's phone fixtures make every test in a
module run as Linux.

Every phone, number and text is invented: connect's stand-in for KDE Connect
(tests/test_linux_texts.py) replaces the bus.
"""
from __future__ import annotations

import asyncio

from tests import test_linux_texts as texts
from tests.linux.foundation.test_begin_before_write import began_before_every_write, seen  # noqa: F401 - fixture
from tests.test_linux_texts import linux, phone  # noqa: F401 - fixtures


class Handed(list):
    """The stand-in phone's list of texts it was given: each one is the write. (begin() is
    asked inside the send, right before the hand-over, as KdeConnect.send asks may_leave().)"""

    def __init__(self, order: list[str]) -> None:
        super().__init__()
        self._order = order

    def append(self, item) -> None:
        self._order.append("write")
        super().append(item)


def test_texts_begin_before_the_phone_is_given_the_text(linux, phone, seen):  # noqa: F811
    """send_message through connect's own stand-in for KDE Connect."""
    phone.sent = Handed(seen)
    phone.after_send.append(texts.copy())                    # the phone shows it as sent

    async def act():
        await texts.ready(phone)
        seen.clear()                                    # only the send itself
        return await texts.carry_out(texts.event())
    asyncio.run(act())
    assert phone.sent == [(texts.ANA, "On my way")]
    assert began_before_every_write(seen), seen
