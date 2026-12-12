"""Fixtures for tests of the Linux build. See tests/linux/README.md.

A fixture skips its test when the program it needs is not installed, except in the CI
live job (LINUX_LIVE=1), where a missing program is a failure.
"""
from __future__ import annotations

import pytest

from tests.linux.harness import need_loopback
from tests.linux.harness.accounts import Dovecot, Radicale, SmtpSink
from tests.linux.harness.buses import Bus
from tests.linux.harness.displays import SwayDisplay, X11Display
from tests.linux.harness.openai_server import FakeOpenAI


def _running(thing):
    try:
        yield thing
    finally:
        thing.stop()


@pytest.fixture
def on_linux(monkeypatch):
    """The service's platform flags say Linux (the suite is pinned to a Mac otherwise)."""
    from service import hostplatform

    monkeypatch.setattr(hostplatform, "IS_MACOS", False)
    monkeypatch.setattr(hostplatform, "IS_LINUX", True)
    monkeypatch.setattr(hostplatform, "IS_INTEL_MAC", False)
    return hostplatform


@pytest.fixture
def session_bus(tmp_path, monkeypatch):
    for bus in _running(Bus(tmp_path)):
        monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", bus.address)
        yield bus


@pytest.fixture
def system_bus(tmp_path, monkeypatch):
    for bus in _running(Bus(tmp_path, system=True)):
        monkeypatch.setenv("DBUS_SYSTEM_BUS_ADDRESS", bus.address)
        yield bus


@pytest.fixture
def fake_openai():
    need_loopback()
    yield from _running(FakeOpenAI())


@pytest.fixture
def mail_server(tmp_path):
    yield from _running(Dovecot(tmp_path))


@pytest.fixture
def tls_mail_server(tmp_path):
    from tests.fakes.smtp_server import authority
    trusted, certificate, key = authority(tmp_path / "certificates")
    for server in _running(Dovecot(tmp_path, tls=(certificate, key))):
        server.authority = trusted
        yield server


@pytest.fixture
def smtp_server():
    need_loopback()
    yield from _running(SmtpSink())


@pytest.fixture
def dav_server(tmp_path):
    yield from _running(Radicale(tmp_path))


@pytest.fixture
def sway(tmp_path):
    yield from _running(SwayDisplay(tmp_path))


@pytest.fixture
def x11(tmp_path):
    yield from _running(X11Display(tmp_path))


@pytest.fixture(params=["wayland", "x11"])
def screen(request, tmp_path):
    """The same test on both kinds of screen."""
    kind = SwayDisplay if request.param == "wayland" else X11Display
    yield from _running(kind(tmp_path))
