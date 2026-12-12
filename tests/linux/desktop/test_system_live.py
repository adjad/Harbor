"""Settings, status, lock and media against real D-Bus services (python-dbusmock templates).

The fixtures start private buses; a missing program or package skips the test (and fails it in
the live CI job). Nothing here touches the real system or session bus.
"""
from __future__ import annotations

import pytest

from service.linux.desktop import media, power, settings, status
from tests.linux.harness import need

NM = "org.freedesktop.NetworkManager"
MOCK = "org.freedesktop.DBus.Mock"


@pytest.fixture(autouse=True)
def _ready(on_linux):
    pytest.importorskip("jeepney")
    need("dbus-daemon", "gdbus")


def test_wifi_off_and_on(system_bus):
    system_bus.mock("networkmanager")
    system_bus.call(NM, "/org/freedesktop/NetworkManager", f"{MOCK}.AddWiFiDevice",
           "'wifi0'", "'wlan0'", "100")
    assert settings.toggle("wifi", False) == "Wi-Fi turned off."
    assert settings.toggle("wifi", True) == "Wi-Fi turned on."


def test_bluetooth_power(system_bus):
    system_bus.mock("bluez5")
    system_bus.call("org.bluez", "/org/bluez", "org.bluez.Mock.AddAdapter", "'hci0'", "'test-computer'")
    assert settings.toggle("bluetooth", False) == "Bluetooth turned off."
    assert settings.toggle("bluetooth", True) == "Bluetooth turned on."
    assert status.system_status("bluetooth").startswith("Bluetooth: on")


def test_battery_section(system_bus):
    system_bus.mock("upower")
    system_bus.call("org.freedesktop.UPower", "/org/freedesktop/UPower",
           f"{MOCK}.AddDischargingBattery", "'BAT0'", "'Test battery'", "64.0", "7200")
    # kind, state, percent, energy, full, rate, to empty, to full, present, icon, warning
    system_bus.call("org.freedesktop.UPower", "/org/freedesktop/UPower", f"{MOCK}.SetupDisplayDevice",
                    "2", "2", "64.0", "64.0", "100.0", "0.0", "7200", "0", "true", "''", "1")
    said = status.system_status("battery")
    assert said.startswith("charge: 64%") and "on battery power" in said


def test_lock_is_confirmed_by_the_session_hint(system_bus, monkeypatch):
    system_bus.mock("logind")
    path = "/org/freedesktop/login1/session/c7"
    system_bus.call("org.freedesktop.login1", "/org/freedesktop/login1", f"{MOCK}.AddSession",
           "'c7'", "'seat0'", "uint32 1000", "'tester'", "true")
    manager = "org.freedesktop.login1.Manager"
    session = "org.freedesktop.login1.Session"
    system_bus.call("org.freedesktop.login1", "/org/freedesktop/login1", f"{MOCK}.AddMethod",
           manager, "LockSession", "s", "",
           f"objects['{path}'].Set('{session}', 'LockedHint', True)")
    monkeypatch.setenv("XDG_SESSION_ID", "c7")
    monkeypatch.setattr(power, "LOCK_NEEDS_ASKING", True)
    assert power.lock_or_sleep("lock") == "Locked the screen."


def test_the_notification_server_is_identified(session_bus):
    session_bus.mock("notification_daemon")
    reason = settings.available()["do_not_disturb"]
    assert reason.startswith("Harbor can't change Do Not Disturb with the notification server")


def test_a_player_is_found_played_and_confirmed(session_bus):
    name, path = "org.mpris.MediaPlayer2.harbortest", "/org/mpris/MediaPlayer2"
    player, root = "org.mpris.MediaPlayer2.Player", "org.mpris.MediaPlayer2"
    session_bus.mock_object(name, path, player)
    session_bus.call(name, path, f"{MOCK}.AddProperty", root, "Identity", "<'Harbor test player'>")
    session_bus.call(name, path, f"{MOCK}.AddProperty", player, "PlaybackStatus", "<'Paused'>")
    session_bus.call(name, path, f"{MOCK}.AddProperty", player, "CanControl", "<true>")
    session_bus.call(name, path, f"{MOCK}.AddProperty", player, "Metadata", "<{'xesam:title': <'Rain'>}>")
    session_bus.call(name, path, f"{MOCK}.AddMethod", player, "Play", "", "",
                     f"self.Set('{player}', 'PlaybackStatus', 'Playing')")
    session_bus.call(name, path, f"{MOCK}.AddMethod", player, "Pause", "", "",
                     f"self.Set('{player}', 'PlaybackStatus', 'Paused')")
    assert media.available() == ""
    assert media.media_control("play", "harbor") == "Playing Rain on Harbor test player."
    assert media.pause_all() == 1
    assert media.media_control("pause") == "Paused Rain on Harbor test player."
