"""The texts entry in Settings on Linux: connecting the phone KDE Connect has paired.
Phones are invented, and nothing here runs a program or reaches a bus."""
from __future__ import annotations

import asyncio
import json

import pytest

try:
    from service.setup import connections           # the Settings screens' part
except ImportError:
    connections = None
needs_screens = pytest.mark.skipif(connections is None, reason="this build has no account screens yet")

from service import hostplatform  # noqa: E402
from service.providers.messages import kdeconnect, setup, source  # noqa: E402

A, B = kdeconnect.Phone("aaaa1111", "First phone", True), kdeconnect.Phone("bbbb2222", "Second phone", True)


class Link:
    def __init__(self, phones):
        self.found, self.problem = phones, None

    def phones(self):
        if isinstance(self.found, Exception):
            raise self.found
        return self.found

    def check(self, device):
        if self.problem:
            raise kdeconnect.Unavailable(self.problem)


@pytest.fixture(autouse=True)
def linux(monkeypatch, tmp_path):
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr("service.paths.moe_dir", lambda: tmp_path)
    if connections is not None:
        monkeypatch.setattr(connections, "_KINDS", {})
    monkeypatch.setattr("service.linux.capabilities.changed", lambda area: None)
    monkeypatch.setattr("service.tools.cache_store.save", lambda *a: None)


def texts(monkeypatch, phones):
    made = source.Source(Link(phones))
    made.start = lambda: None
    monkeypatch.setattr(source, "SOURCE", made)
    setup.register()
    return made


def start(kind, values=None, account=None):
    return asyncio.run(connections.start(kind, values or {}, account))


@needs_screens
def test_connecting_the_paired_phone_turns_texts_on(monkeypatch):
    texts(monkeypatch, [A])
    assert connections.listing()[0]["accounts"] == []
    assert start("phone")["state"] == "ok"
    assert source.chosen() == {"device": A.id, "name": A.name}
    assert [a["label"] for a in connections.listing()[0]["accounts"]] == ["First phone"]
    asyncio.run(connections.remove("phone", A.id))
    assert source.chosen() is None


@pytest.mark.parametrize("phones", [[], [A, B], [kdeconnect.Phone("aaaa1111", "First phone", False)],
                                    kdeconnect.Unavailable(kdeconnect.MISSING), RuntimeError("no bus")],
                         ids=["none", "two", "out of reach", "no KDE Connect", "no bus"])
@needs_screens
def test_anything_unclear_connects_nothing_and_says_what_to_do(monkeypatch, phones):
    texts(monkeypatch, phones)
    result = start("phone")
    assert result["state"] == "retry" and result["detail"].endswith(".") and source.chosen() is None


@needs_screens
def test_a_phone_that_does_not_share_texts_is_not_connected(monkeypatch):
    texts(monkeypatch, [A]).link.problem = kdeconnect.NO_PERMISSION
    assert start("phone")["detail"] == kdeconnect.WHY[kdeconnect.NO_PERMISSION]
    assert source.chosen() is None
