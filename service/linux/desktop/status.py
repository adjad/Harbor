"""How this computer is doing: battery, memory, disk, network, Bluetooth, focus and sound.

A part the machine lacks is left out and what can't be read stays unknown.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
from pathlib import Path

from service.linux import bus
from service.linux.bus import BusError
from service.linux.desktop import levels, proc, settings

# Module level so tests can point them at made-up files.
PROC = Path("/proc")
SYS = Path("/sys")
OS_RELEASE = (Path("/etc/os-release"), Path("/usr/lib/os-release"))

UPOWER = "org.freedesktop.UPower"
_DEVICE = "org.freedesktop.UPower.Device"
NM = "org.freedesktop.NetworkManager"
BLUEZ = "org.bluez"
_SECTIONS = ("overview", "battery", "network", "bluetooth", "focus", "sound")


def _clean(text, limit: int = 60) -> str:
    plain = "".join(ch if ch.isprintable() else " " for ch in str(text))
    return " ".join(plain.split())[:limit]


def _read(path: Path) -> str:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return ""


def _hours(seconds: float) -> str:
    minutes = int(seconds // 60)
    return f"{minutes // 60}h{minutes % 60:02d}m"


# -- battery --------------------------------------------------------------------------

def _battery_text(percent: float, state: int, to_empty: int, to_full: int,
                  health: float | None, cycles: int | None) -> str:
    parts = [f"charge: {round(percent)}%"]
    if state == 4:
        parts.append("fully charged")
    elif state == 1:
        parts.append("charging" + (f", about {_hours(to_full)} until full" if to_full > 0 else ""))
    elif state == 5:
        parts.append("plugged in, not charging")
    elif state == 2:
        parts.append("on battery power" + (f", about {_hours(to_empty)} left" if to_empty > 0 else ""))
    elif state == 3:
        parts.append("empty")
    if cycles is not None and cycles >= 0:
        parts.append(f"{cycles} charge cycles")
    if health:
        parts.append(f"battery health: {min(round(health), 100)}% of original design capacity "
                     f"({'Normal' if health >= 80 else 'Worn'})")
    return "; ".join(parts)


def _upower() -> str | None:
    """The battery line from UPower, or None when it isn't there or has no battery."""
    try:
        with bus.connect("system") as system:
            if not system.has(UPOWER, activatable=True):
                return None
            shown = system.get_all(UPOWER, "/org/freedesktop/UPower/devices/DisplayDevice", _DEVICE)
            if not shown.get("IsPresent") or "Percentage" not in shown:
                return None
            full = design = 0.0
            capacity, cycles = None, None
            for path in system.call(UPOWER, "/org/freedesktop/UPower", UPOWER, "EnumerateDevices")[0]:
                try:
                    one = system.get_all(UPOWER, path, _DEVICE)
                except BusError:
                    continue
                if one.get("Type") != 2 or not one.get("IsPresent", True):
                    continue
                full += float(one.get("EnergyFull") or 0)
                design += float(one.get("EnergyFullDesign") or 0)
                capacity = capacity or float(one.get("Capacity") or 0) or None
                if cycles is None and int(one.get("ChargeCycles", -1)) >= 0:
                    cycles = int(one["ChargeCycles"])
            health = full / design * 100 if full > 0 and design > 0 else capacity
            return _battery_text(float(shown["Percentage"]), int(shown.get("State", 0)),
                                 int(shown.get("TimeToEmpty", 0)), int(shown.get("TimeToFull", 0)),
                                 health, cycles)
    except (BusError, TypeError, ValueError):
        return None


def _number(path: Path) -> float | None:
    try:
        return float(_read(path).strip())
    except ValueError:
        return None


def _sysfs_battery() -> str | None:
    """The same from /sys/class/power_supply, for a computer without UPower."""
    cells = []
    try:
        entries = sorted((SYS / "class" / "power_supply").iterdir())
    except OSError:
        return None
    for entry in entries:
        if _read(entry / "type").strip() == "Battery" and _read(entry / "scope").strip() != "Device":
            cells.append(entry)
    if not cells:
        return None
    levels_ = [_number(c / "capacity") for c in cells]
    if None in levels_:
        return None
    states = {_read(c / "status").strip() for c in cells}
    state = (1 if "Charging" in states else 2 if "Discharging" in states else
             4 if states == {"Full"} else 5 if "Not charging" in states else 0)
    full = design = 0.0
    for kind in ("energy", "charge"):
        got = [(_number(c / f"{kind}_full"), _number(c / f"{kind}_full_design")) for c in cells]
        if all(a and b for a, b in got):
            full, design = sum(a for a, _ in got), sum(b for _, b in got)
            break
    cycles = next((int(n) for c in cells if (n := _number(c / "cycle_count")) is not None and n >= 0), None)
    return _battery_text(sum(levels_) / len(levels_), state, 0, 0,
                         full / design * 100 if full and design else None, cycles)


def battery() -> str | None:
    return _upower() or _sysfs_battery()


def _battery_section() -> str:
    return battery() or "(This computer has no battery that Harbor can read.)"


# -- network --------------------------------------------------------------------------

def _public_ip() -> str:
    """The same lookup the Mac build makes. "" when it can't be done."""
    try:
        import httpx
        found = httpx.get("https://api.ipify.org", timeout=6)
        if found.status_code == 200:
            return str(ipaddress.ip_address(found.text.strip()))
    except Exception:  # noqa: BLE001 - offline, blocked or not an address: leave the line out
        pass
    return ""


def _nm_network() -> tuple[list[str], int] | None:
    """(lines, connectivity) from NetworkManager, or None when it isn't there."""
    lines: list[str] = []
    try:
        with bus.connect("system") as system:
            if not system.has(NM):
                return None
            manager = system.get_all(NM, "/org/freedesktop/NetworkManager", NM)
            for path in manager.get("ActiveConnections", []):
                active = system.get_all(NM, path, NM + ".Connection.Active")
                kind = active.get("Type", "")
                devices = active.get("Devices", [])
                name = ""
                if devices:
                    name = _clean(system.get(NM, devices[0], NM + ".Device", "Interface"), 20)
                if kind == "802-11-wireless":
                    label = "Wi-Fi"
                elif kind == "802-3-ethernet":
                    label = f"Ethernet, {name}" if name else "Ethernet"
                else:
                    continue
                config = active.get("Ip4Config", "/")
                if config and config != "/":
                    for entry in system.get(NM, config, NM + ".IP4Config", "AddressData"):
                        lines.append(f"Local IP ({label}): {_clean(entry.get('address', ''), 45)}")
                if kind == "802-11-wireless" and devices:
                    point = system.get(NM, devices[0], NM + ".Device.Wireless", "ActiveAccessPoint")
                    if point and point != "/":
                        ssid = system.get(NM, point, NM + ".AccessPoint", "Ssid")
                        lines.append(f"Wi-Fi network: {_clean(bytes(ssid).decode('utf-8', 'replace'), 32)}")
            return lines, int(manager.get("Connectivity", 0))
    except (BusError, TypeError, ValueError, AttributeError):
        return None


def _ip_network() -> list[str]:
    done = proc.run(["ip", "-j", "addr"], timeout=3.0)
    try:
        links = json.loads(done.out) if done.ok else []
    except ValueError:
        return []
    lines = []
    for link in links if isinstance(links, list) else []:
        name = _clean(link.get("ifname", ""), 20)
        if not name or name == "lo" or link.get("operstate") not in ("UP", "UNKNOWN"):
            continue
        wireless = (SYS / "class" / "net" / name / "wireless").exists()
        if not wireless and not name.startswith(("en", "eth")):
            continue
        for info in link.get("addr_info", []):
            if info.get("family") == "inet":
                label = "Wi-Fi" if wireless else f"Ethernet, {name}"
                lines.append(f"Local IP ({label}): {_clean(info.get('local', ''), 45)}")
    return lines


_CONNECTIVITY = {1: "Internet: not connected.", 2: "Internet: the network wants a sign-in first.",
                 3: "Internet: the network is connected but has no internet.", 4: "Internet: working."}


def _network_section() -> str:
    found = _nm_network()
    lines, connectivity = found if found else (_ip_network(), 0)
    if connectivity in _CONNECTIVITY:
        lines.append(_CONNECTIVITY[connectivity])
    if connectivity != 1 and (ip := _public_ip()):
        lines.append(f"Public IP: {ip}")
    return "\n".join(lines) if lines else "(couldn't determine network info.)"


# -- Bluetooth ------------------------------------------------------------------------

def _bluetooth_section() -> str:
    try:
        with bus.connect("system") as system:
            if not system.has(BLUEZ, activatable=True):
                return "(Bluetooth isn't available here: Harbor needs BlueZ, the bluez package.)"
            objects = system.call(BLUEZ, "/", "org.freedesktop.DBus.ObjectManager",
                                  "GetManagedObjects")[0]
    except BusError:
        return "(couldn't read Bluetooth status)"
    adapters = [found[BLUEZ + ".Adapter1"] for found in objects.values() if BLUEZ + ".Adapter1" in found]
    if not adapters:
        return "(This computer has no Bluetooth.)"
    on = any(a.get("Powered") for a in adapters)
    lines = [f"Bluetooth: {'on' if on else 'off'}"]
    devices = [found for found in objects.values()
               if found.get(BLUEZ + ".Device1", {}).get("Connected")]
    if not on:
        return lines[0]
    if not devices:
        return f"{lines[0]}\nNo devices currently connected."
    lines.append(f"{len(devices)} device(s) connected:")
    for found in devices:
        device = found[BLUEZ + ".Device1"]
        name = _clean(device.get("Alias") or device.get("Name") or "Unnamed device")
        battery_level = found.get(BLUEZ + ".Battery1", {}).get("Percentage")
        lines.append(f"  - {name}" + (f", battery {battery_level}%" if isinstance(battery_level, int) else ""))
    return "\n".join(lines)


# -- focus and sound ------------------------------------------------------------------

def _focus_section() -> str:
    on, reason = settings.dnd_state()
    if on is None:
        return f"I can't tell whether Do Not Disturb is on. {reason}".strip()
    return f"Do Not Disturb is {'on' if on else 'off'}."


def _sound_section() -> str:
    out = levels.volume()
    if out is None:
        return "I couldn't read the volume on this computer."
    line = f"Output volume: {out[0]}%" + (", muted" if out[1] else "") + "."
    mic = levels.microphone()
    if mic is not None:
        line += f" Input (microphone) volume: {mic[0]}%" + (", muted" if mic[1] else "") + "."
    return line


# -- overview -------------------------------------------------------------------------

def _os_name() -> str:
    for path in OS_RELEASE:
        found = re.search(r'^PRETTY_NAME=(.*)$', _read(path), re.M)
        if found:
            return _clean(found.group(1).strip().strip("\"'"))
    return ""


def _meminfo() -> dict[str, int]:
    found = {}
    for line in _read(PROC / "meminfo").splitlines():
        key, _, rest = line.partition(":")
        if rest.split()[:1] and rest.split()[0].isdigit():
            found[key] = int(rest.split()[0]) * 1024
    return found


def _pressure(available_share: float) -> str:
    """Stall time from PSI, else a guess from how much memory is left."""
    found = re.search(r"some avg10=([\d.]+)", _read(PROC / "pressure" / "memory"))
    if found:
        stalled = float(found.group(1))
        return "low" if stalled < 5 else "moderate" if stalled < 20 else "high"
    return "low" if available_share >= 0.2 else "moderate" if available_share >= 0.1 else "high"


def _size(n: float) -> str:
    return f"{n / 1e12:.1f} TB" if n >= 1e12 else f"{n / 1e9:.0f} GB" if n >= 1e10 else f"{n / 1e9:.1f} GB"


def _data_folder() -> str:
    folder = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    while folder and not os.path.exists(folder) and folder != os.path.dirname(folder):
        folder = os.path.dirname(folder)
    return folder or "/"


def _uptime(seconds: float) -> str:
    days, rest = divmod(int(seconds), 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    parts = [(days, "day"), (hours, "hour"), (minutes, "minute")]
    shown = [f"{n} {word}{'' if n == 1 else 's'}" for n, word in parts if n][:2]
    return ", ".join(shown) or "under a minute"


def _resources() -> str:
    lines: list[str] = []
    if name := _os_name():
        lines.append(f"System: {name}")
    memory = _meminfo()
    if memory.get("MemTotal"):
        lines.append(f"Installed memory: {round(memory['MemTotal'] / (1 << 30))} GB")
    try:
        disk = os.statvfs(_data_folder())
        total, free = disk.f_blocks * disk.f_frsize, disk.f_bavail * disk.f_frsize
        used = (disk.f_blocks - disk.f_bfree) * disk.f_frsize
        if total and used + free:
            lines.append(f"Disk: {_size(free)} free of {_size(total)} ({round(used * 100 / (used + free))}% used)")
    except OSError:
        pass
    if memory.get("MemTotal") and "MemAvailable" in memory:
        share = memory["MemAvailable"] / memory["MemTotal"]
        lines.append(f"Memory: {round(share * 100)}% available, pressure {_pressure(share)}")
    try:
        load = os.getloadavg()
        lines.append(f"CPU load: {load[0]:.2f} (1m), {load[1]:.2f} (5m), across {os.cpu_count()} cores")
    except OSError:
        pass
    up = _read(PROC / "uptime").split()
    if up:
        try:
            lines.append(f"Uptime: {_uptime(float(up[0]))}")
        except ValueError:
            pass
    return "\n".join(lines) if lines else "(could not read system status)"


def _overview() -> str:
    text = battery()
    return (f"Battery: {text}\n" if text else "") + _resources()


_PARTS = {"overview": _overview, "battery": _battery_section, "network": _network_section,
          "bluetooth": _bluetooth_section, "focus": _focus_section, "sound": _sound_section}


def system_status(section: str = "overview") -> str:
    section = (section or "overview").strip().lower()
    section = "sound" if section == "volume" else section
    if section not in _PARTS:
        return (f"(error: unknown section {_clean(section, 30)!r}. Use overview, battery, network, "
                "bluetooth, focus, or sound.)")
    try:
        return _PARTS[section]()
    except Exception:  # noqa: BLE001 - a status question never fails the turn
        return f"(I couldn't read the {section} status on this computer.)"
