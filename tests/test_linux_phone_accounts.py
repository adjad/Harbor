"""The two phone entries in Settings on Linux: texts (KDE Connect) and the phone app's link.
Phones and codes are invented, and nothing here runs a program or reaches a bus."""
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
from service.phone_gateway import connection, linux_setup, qr  # noqa: E402
from service.providers.messages import kdeconnect, setup, source  # noqa: E402

A, B = kdeconnect.Phone("aaaa1111", "First phone", True), kdeconnect.Phone("bbbb2222", "Second phone", True)
SECRET = "harbor://pair?token=invented-secret"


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


@pytest.fixture
def gateway(monkeypatch):
    """With the socket the service doesn't have on Linux yet."""
    from service.phone_gateway import backend
    monkeypatch.setattr(backend, "LINUX_HAS_SOCKET", True)
    done = []
    monkeypatch.setattr(linux_setup, "saved_devices", lambda: [
        {"id": "d1", "name": "Old phone", "last_seen": None, "waiting": True, "unused_90_days": False}])
    monkeypatch.setattr(linux_setup, "revoke", lambda i: done.append(("revoke", i)))
    monkeypatch.setattr(linux_setup, "start_pairing", lambda name: done.append(("pair", name)) or {
        "url": SECRET, "expires_in": 600, "device_id": "d2", "name": name, "service": "", "service_ok": True})
    connection.register()
    return done


@needs_screens
def test_pairing_shows_a_code_and_keeps_its_secret_out_of_the_words(gateway, monkeypatch):
    monkeypatch.setattr(qr, "matrix_text", lambda text: "10\n01")
    result = start("harbor_phone", {"name": "My phone"})
    assert (result["state"], result["qr"], result["expires_in"]) == ("pair", "10\n01", 600)
    assert "invented-secret" not in json.dumps(result) and gateway == [("pair", "My phone")]


@needs_screens
def test_a_new_code_for_a_phone_replaces_the_old_one_only_once_it_exists(gateway, monkeypatch):
    monkeypatch.setattr(qr, "matrix_text", lambda text: "1")
    start("harbor_phone", {"name": "My phone"}, "d1")
    assert gateway == [("pair", "My phone"), ("revoke", "d1")]


@needs_screens
def test_no_phone_is_paired_when_no_code_can_be_drawn(gateway, monkeypatch):
    monkeypatch.setattr(qr, "matrix_text", lambda text: None)
    assert start("harbor_phone", {"name": "My phone"})["state"] == "retry" and gateway == []
    monkeypatch.setattr(qr, "matrix_text", lambda text: None if text == SECRET else "1")
    assert start("harbor_phone", {"name": "My phone"})["state"] == "retry"
    assert gateway == [("pair", "My phone"), ("revoke", "d2")]


@needs_screens
def test_the_code_is_a_real_qr_code():
    pytest.importorskip("segno")
    rows = qr.matrix_text(SECRET).split("\n")
    assert len(rows) >= 21 and {len(r) for r in rows} == {len(rows)} and rows[0].startswith("1111111")


def test_the_services_port_is_wanted_only_while_a_phone_is_paired(monkeypatch):
    """service/linux/local_port.py is foundation's; until a build has it, nothing is asked."""
    import asyncio
    import importlib.machinery
    import sys
    import types
    import service.linux
    from service.phone_gateway import backend, connection, linux_setup
    monkeypatch.setattr(backend, "linux_problem", lambda: "")
    asked, phones = [], [{"id": "a"}]

    async def set_wanted(reason, on):
        asked.append((reason, on))
    port = types.ModuleType("service.linux.local_port")
    port.__spec__ = importlib.machinery.ModuleSpec("service.linux.local_port", None)
    port.set_wanted = set_wanted
    monkeypatch.setitem(sys.modules, "service.linux.local_port", port)
    monkeypatch.setattr(service.linux, "local_port", port, raising=False)
    monkeypatch.setattr(linux_setup, "saved_devices", lambda: list(phones))
    monkeypatch.setattr(linux_setup, "revoke", lambda device: phones.clear())
    asyncio.run(connection.keep_port())
    asyncio.run(connection.remove("a"))
    assert asked == [("phone", True), ("phone", False)]

    # A code that ran out with no phone closes it too, and nothing is asked while nothing changed.
    asked.clear()
    phones.append({"id": "b"})
    looks = []

    async def look(seconds):
        looks.append(seconds)
        if len(looks) == 2:
            phones.clear()
        if len(looks) == 4:
            raise asyncio.CancelledError
    monkeypatch.setattr(connection.asyncio, "sleep", look)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(connection.watch_port())
    assert asked == [("phone", True), ("phone", False)]


def test_settings_offer_no_phone_link_and_no_port_is_asked_for_on_linux_yet(monkeypatch):
    import asyncio
    import importlib.machinery
    import sys
    import types
    import service.linux
    from service import hostplatform
    from service.linux.features import messages
    from service.phone_gateway import backend, connection, linux_setup
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    asked = []

    async def set_wanted(reason, on):
        asked.append((reason, on))
    port = types.ModuleType("service.linux.local_port")
    port.__spec__ = importlib.machinery.ModuleSpec("service.linux.local_port", None)
    port.set_wanted = set_wanted
    monkeypatch.setitem(sys.modules, "service.linux.local_port", port)
    monkeypatch.setattr(service.linux, "local_port", port, raising=False)
    monkeypatch.setattr(linux_setup, "saved_devices", lambda: [{"id": "a"}])
    asyncio.run(connection.keep_port())
    assert asked == [("phone", False)]                  # even with a phone saved
    screens = types.ModuleType("service.setup.connections")
    screens.register = lambda kind: pytest.fail("the phone link was offered")
    monkeypatch.setitem(sys.modules, "service.setup.connections", screens)
    connection.register()
    assert ("phone app", "missing", backend.NOT_ON_LINUX) in messages.doctor()
