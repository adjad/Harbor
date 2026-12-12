"""system_status on a made-up /proc, /sys and set of buses."""
from __future__ import annotations

import json
import os

import pytest

from service.linux.desktop import levels, status
from tests.linux.desktop.fakes import FakeBus, Programs, use_buses

UP, DISPLAY = "org.freedesktop.UPower", "/org/freedesktop/UPower/devices/DisplayDevice"
DEV = "org.freedesktop.UPower.Device"
NM = "org.freedesktop.NetworkManager"


@pytest.fixture(autouse=True)
def machine(tmp_path, monkeypatch):
    monkeypatch.setattr(levels, "_SETTLE_SECONDS", 0)
    monkeypatch.setattr(status, "PROC", tmp_path / "proc")
    monkeypatch.setattr(status, "SYS", tmp_path / "sys")
    monkeypatch.setattr(status, "OS_RELEASE", (tmp_path / "os-release",))
    monkeypatch.setattr(status, "_public_ip", lambda: "203.0.113.9")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    (tmp_path / "proc").mkdir()
    (tmp_path / "sys").mkdir()
    return tmp_path


def laptop():
    return FakeBus(
        props={(UP, DISPLAY, DEV): {"IsPresent": True, "Percentage": 81.0, "State": 2, "TimeToEmpty": 7500,
                                    "TimeToFull": 0, "Type": 2},
               (UP, "/b0", DEV): {"Type": 2, "IsPresent": True, "Capacity": 88.0, "EnergyFull": 44.0,
                                  "EnergyFullDesign": 50.0, "ChargeCycles": 212},
               (UP, "/mouse", DEV): {"Type": 5, "IsPresent": True}},
        methods={(UP, UP, "EnumerateDevices"): (["/b0", "/mouse"],)})


def test_battery_from_upower(monkeypatch):
    use_buses(monkeypatch, system=laptop())
    assert status.system_status("battery") == (
        "charge: 81%; on battery power, about 2h05m left; 212 charge cycles; "
        "battery health: 88% of original design capacity (Normal)")


def test_unknown_stays_unknown(monkeypatch):
    system = laptop()
    system.props[(UP, "/b0", DEV)].update(ChargeCycles=-1, EnergyFull=0.0, Capacity=0.0)
    system.props[(UP, DISPLAY, DEV)].update(TimeToEmpty=0, State=0)
    use_buses(monkeypatch, system=system)
    assert status.system_status("battery") == "charge: 81%"


def test_battery_from_sysfs_and_none_at_all(monkeypatch, machine):
    use_buses(monkeypatch, system=None)
    assert status.system_status("battery") == "(This computer has no battery that Harbor can read.)"
    assert not status.system_status().startswith("Battery:")
    base = machine / "sys" / "class" / "power_supply"
    cell = base / "BAT0"
    cell.mkdir(parents=True)
    for name, text in {"type": "Battery", "capacity": "55", "status": "Charging", "cycle_count": "90",
                       "energy_full": "40000000", "energy_full_design": "50000000"}.items():
        (cell / name).write_text(text + "\n")
    (base / "AC").mkdir()
    (base / "AC" / "type").write_text("Mains\n")
    assert status.system_status("battery") == ("charge: 55%; charging; 90 charge cycles; "
                                               "battery health: 80% of original design capacity (Normal)")
    assert status.system_status().startswith("Battery: charge: 55%")


def test_overview_reads_proc_and_os_release(monkeypatch, machine):
    use_buses(monkeypatch, system=None)
    (machine / "os-release").write_text('NAME="Test"\nPRETTY_NAME="Test Linux 1.0"\n')
    (machine / "proc" / "meminfo").write_text("MemTotal: 16384000 kB\nMemFree: 1 kB\nMemAvailable: 8192000 kB\n")
    (machine / "proc" / "uptime").write_text("266400.55 1000.00\n")
    (machine / "proc" / "pressure").mkdir()
    (machine / "proc" / "pressure" / "memory").write_text("some avg10=0.30 avg60=0.10 avg300=0.00 total=5\n")
    text = status.system_status()
    assert "System: Test Linux 1.0" in text
    assert "Installed memory: 16 GB" in text
    assert "Memory: 50% available, pressure low" in text
    assert "Uptime: 3 days, 2 hours" in text
    assert "Disk: " in text and "CPU load: " in text
    # With pressure accounting off, the share of memory left decides.
    (machine / "proc" / "pressure" / "memory").unlink()
    (machine / "proc" / "meminfo").write_text("MemTotal: 16384000 kB\nMemAvailable: 819200 kB\n")
    assert "Memory: 5% available, pressure high" in status.system_status()


def test_disk_is_measured_where_the_data_lives(monkeypatch, machine):
    use_buses(monkeypatch, system=None)
    asked = []

    class Disk:
        f_frsize, f_blocks, f_bfree, f_bavail = 4096, 100_000_000, 40_000_000, 35_000_000
    monkeypatch.setattr(os, "statvfs", lambda p: asked.append(p) or Disk())
    monkeypatch.setenv("XDG_DATA_HOME", str(machine / "not" / "made" / "yet"))
    assert "Disk: 143 GB free of 410 GB (63% used)" in status.system_status()
    assert asked == [str(machine)]                  # the nearest folder that exists


def nm_bus(connectivity=4):
    act = NM + ".Connection.Active"
    props = {
        (NM, "/org/freedesktop/NetworkManager", NM): {"ActiveConnections": ["/a/1", "/a/2"],
                                                       "Connectivity": connectivity},
        (NM, "/a/1", act): {"Type": "802-11-wireless", "Devices": ["/d/1"], "Ip4Config": "/ip/1"},
        (NM, "/a/2", act): {"Type": "802-3-ethernet", "Devices": ["/d/2"], "Ip4Config": "/"},
        (NM, "/d/1", NM + ".Device"): {"Interface": "wlp3s0"},
        (NM, "/d/2", NM + ".Device"): {"Interface": "enp4s0"},
        (NM, "/ip/1", NM + ".IP4Config"): {"AddressData": [{"address": "192.168.1.20", "prefix": 24}]},
        (NM, "/d/1", NM + ".Device.Wireless"): {"ActiveAccessPoint": "/ap/1"},
        (NM, "/ap/1", NM + ".AccessPoint"): {"Ssid": "Café \x1b[31mWiFi".encode()},
    }
    return FakeBus(props=props)


def test_network_from_networkmanager(monkeypatch):
    use_buses(monkeypatch, system=nm_bus())
    assert status.system_status("network").splitlines() == [
        "Local IP (Wi-Fi): 192.168.1.20", "Wi-Fi network: Café [31mWiFi",
        "Internet: working.", "Public IP: 203.0.113.9"]


def test_no_connection_does_not_wait_on_the_public_lookup(monkeypatch):
    monkeypatch.setattr(status, "_public_ip", lambda: pytest.fail("looked up the public address"))
    use_buses(monkeypatch, system=nm_bus(connectivity=1))
    assert status.system_status("network").endswith("Internet: not connected.")


def test_network_falls_back_to_ip_addr(monkeypatch, machine):
    use_buses(monkeypatch, system=None)
    (machine / "sys" / "class" / "net" / "wlan0" / "wireless").mkdir(parents=True)
    links = [{"ifname": "lo", "operstate": "UNKNOWN", "addr_info": [{"family": "inet", "local": "127.0.0.1"}]},
             {"ifname": "wlan0", "operstate": "UP", "addr_info": [{"family": "inet6", "local": "fe80::1"},
                                                                  {"family": "inet", "local": "10.0.0.7"}]},
             {"ifname": "eth0", "operstate": "DOWN", "addr_info": [{"family": "inet", "local": "10.0.0.8"}]},
             {"ifname": "docker0", "operstate": "UP", "addr_info": [{"family": "inet", "local": "172.17.0.1"}]}]
    Programs(monkeypatch, {("ip", "-j", "addr"): json.dumps(links)})
    assert status.system_status("network") == "Local IP (Wi-Fi): 10.0.0.7\nPublic IP: 203.0.113.9"


def test_network_with_nothing(monkeypatch):
    monkeypatch.setattr(status, "_public_ip", lambda: "")
    use_buses(monkeypatch, system=None)
    Programs(monkeypatch)
    assert status.system_status("network") == "(couldn't determine network info.)"


def bluez_bus(powered=True):
    b = "org.bluez"
    objects = {"/hci0": {b + ".Adapter1": {"Powered": powered}},
               "/hci0/dev_1": {b + ".Device1": {"Connected": True, "Alias": "Head\nphones\x1b", "Name": "WH"},
                               b + ".Battery1": {"Percentage": 80}},
               "/hci0/dev_2": {b + ".Device1": {"Connected": False, "Alias": "Old speaker"}}}
    return FakeBus(methods={(b, "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"): (objects,)})


def test_bluetooth_lists_what_is_connected(monkeypatch):
    use_buses(monkeypatch, system=bluez_bus())
    assert status.system_status("bluetooth") == "Bluetooth: on\n1 device(s) connected:\n  - Head phones, battery 80%"
    use_buses(monkeypatch, system=bluez_bus(powered=False))
    assert status.system_status("bluetooth") == "Bluetooth: off"
    use_buses(monkeypatch, system=FakeBus(methods={("org.bluez", "org.freedesktop.DBus.ObjectManager",
                                                    "GetManagedObjects"): ({},)}))
    assert status.system_status("bluetooth") == "(This computer has no Bluetooth.)"


def test_sound_and_focus(monkeypatch):
    Programs(monkeypatch, {("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"): "Volume: 0.35 [MUTED]\n",
                           ("wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"): "Volume: 0.80\n"})
    assert status.system_status("volume") == "Output volume: 35%, muted. Input (microphone) volume: 80%."
    Programs(monkeypatch)
    assert status.system_status("sound") == "I couldn't read the volume on this computer."
    n = "org.freedesktop.Notifications"

    def server(name):
        return FakeBus(methods={(n, n, "GetServerInformation"): (name, "x", "1", "1.2")})
    use_buses(monkeypatch, session=server("dunst"))
    Programs(monkeypatch, {("dunstctl", "is-paused"): "true\n"})
    assert status.system_status("focus") == "Do Not Disturb is on."
    use_buses(monkeypatch, session=server("cosmic-notifications"))
    assert status.system_status("focus").startswith("I can't tell whether Do Not Disturb is on.")


def test_an_unknown_section_and_a_failing_one(monkeypatch):
    assert status.system_status("secrets").startswith("(error: unknown section 'secrets'. Use overview, battery,")
    monkeypatch.setitem(status._PARTS, "sound", lambda: 1 / 0)
    assert status.system_status("sound") == "(I couldn't read the sound status on this computer.)"
