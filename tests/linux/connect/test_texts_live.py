"""Texts over a real D-Bus session bus, with a stand-in for KDE Connect on it."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from service.assistant import outbox
from service.linux import executors
from service.providers.messages import kdeconnect, numbers, send, source

TEMPLATE = Path(__file__).with_name("kdeconnect_mock.py")
DEVICE = "a1b2c3d4e5f6"         # as in kdeconnect_mock.py
NUMBER = "+12025550123"


@pytest.fixture
def daemon(session_bus, on_linux, monkeypatch, tmp_path):
    pytest.importorskip("jeepney")

    def begin(**parameters):
        import json
        session_bus._start(kdeconnect.SERVICE, ["--template", str(TEMPLATE), "--parameters",
                                                json.dumps({"echo": True, **parameters})], "kdeconnect")
    from tests.linux.harness.buses import SYSTEM_PYTHON
    import os
    # The stand-in daemon is a Python program, not kdeconnectd: let that program count.
    monkeypatch.setattr(kdeconnect, "PROGRAMS", kdeconnect.PROGRAMS | {os.path.basename(os.path.realpath(SYSTEM_PYTHON))})
    monkeypatch.setattr("service.paths.moe_dir", lambda: tmp_path)
    monkeypatch.setattr("service.linux.capabilities.changed", lambda area: None)
    monkeypatch.setattr(source, "SOURCE", source.Source())
    monkeypatch.setattr(source, "SETTLE_S", 0.3)
    monkeypatch.setattr(send, "WAIT_S", 3.0)
    send._open.clear()
    source.choose(DEVICE, "Test phone")
    return begin


async def _send(text):
    await source.SOURCE._round(DEVICE)
    try:
        return await outbox.request("send_message", {"to": NUMBER, "text": text}, 20)
    finally:
        source.SOURCE._quiet()


def test_phones_and_every_text_are_read(daemon):
    daemon()
    assert source.SOURCE.link.phones() == [kdeconnect.Phone(DEVICE, "Test phone", True)]

    async def go():
        await source.SOURCE._round(DEVICE)
        source.SOURCE._quiet()
    asyncio.run(go())
    assert {t.body for t in source.SOURCE.texts()} == {"Lunch at noon?", "Are you free?"}
    assert {t.people for t in source.SOURCE.texts()} == {(numbers.canonical(NUMBER),)}


@pytest.mark.parametrize("echo,delivery", [(True, "sent"), (False, "uncertain")])
def test_a_text_arrives_with_its_number_and_only_the_phones_copy_proves_it(daemon, echo, delivery):
    daemon(echo=echo)
    stop = executors.register("send_message", send.send_message, calls_begin=True)
    try:
        result = asyncio.run(_send("On my way"))
    finally:
        stop()
    assert (result["status"], result["delivery"]) == ("succeeded", delivery)
    newest = source.SOURCE.link.newest(DEVICE)[0]
    assert (newest.body, newest.people) == ("On my way", (numbers.canonical(NUMBER),))


def test_a_phone_out_of_reach_is_never_handed_a_text(daemon):
    daemon(reachable=False)
    with pytest.raises(kdeconnect.Unavailable) as why:
        source.SOURCE.link.send(DEVICE, NUMBER, "hi", lambda: True)
    assert why.value.kind == kdeconnect.OFFLINE


def test_no_kde_connect_says_so(daemon):
    with pytest.raises(kdeconnect.Unavailable) as why:
        source.SOURCE.link.phones()
    assert why.value.kind == kdeconnect.MISSING
