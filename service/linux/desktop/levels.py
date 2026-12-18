"""Volume and screen brightness: set, then read back what the desktop really holds."""
from __future__ import annotations

import re
import time
from pathlib import Path

from service.linux import bus
from service.linux.bus import BusError
from service.linux.desktop import proc

# Brightness below 5 percent can leave the screen too dark to find the way back, so it must
# always be confirmed with the person first. service/safety/policy.py (linux_always_asks)
# confirms it in every mode, from the same 5 percent. False refuses it here as well.
LOW_BRIGHTNESS_ASKS = True
LOW_BRIGHTNESS = 5

BACKLIGHT = Path("/sys/class/backlight")      # module level so tests can point it elsewhere
_SETTLE_SECONDS = 1.5
_LOGIND = "org.freedesktop.login1"
_NO_SCREEN = ("This computer has no screen brightness Harbor can set. An external monitor is "
              "set with its own buttons.")
_NO_AUDIO = "Harbor needs PipeWire's wpctl or PulseAudio's pactl to change the sound."
_SINK, _SOURCE = "@DEFAULT_AUDIO_SINK@", "@DEFAULT_AUDIO_SOURCE@"


def settle(read, ok):
    """Read until `ok(value)` or time runs out: a desktop may take a moment to apply a change."""
    end = time.monotonic() + _SETTLE_SECONDS
    while True:
        value = read()
        if ok(value) or time.monotonic() >= end:
            return value
        time.sleep(0.1)


# -- audio ----------------------------------------------------------------------------

def audio_reason() -> str:
    return "" if proc.which("wpctl") or proc.which("pactl") else _NO_AUDIO


def _wpctl_read(target: str) -> tuple[int, bool] | None:
    """wpctl prints "Volume: 0.40" and adds " [MUTED]" when muted."""
    done = proc.run(["wpctl", "get-volume", target], timeout=3.0)
    found = re.search(r"Volume:\s*([\d.]+)(\s*\[MUTED\])?", done.out) if done.ok else None
    if not found:
        return None
    try:
        return round(float(found.group(1)) * 100), bool(found.group(2))
    except ValueError:
        return None


# pactl translates "Mute: yes" ("Stumm: ja"); it is read in English whatever the system speaks.
_ENGLISH = {"LC_ALL": "C", "LANGUAGE": "C"}


def _pactl_read(kind: str) -> tuple[int, bool] | None:
    """kind is "sink" or "source". pactl prints one "NN%" per channel and "Mute: yes|no"."""
    default = "@DEFAULT_SINK@" if kind == "sink" else "@DEFAULT_SOURCE@"
    level = proc.run(["pactl", f"get-{kind}-volume", default], timeout=3.0, env=_ENGLISH)
    mute = proc.run(["pactl", f"get-{kind}-mute", default], timeout=3.0, env=_ENGLISH)
    found = re.search(r"(\d+)%", level.out) if level.ok else None
    if not found:
        return None
    return int(found.group(1)), mute.ok and "yes" in mute.out.lower()


def _read(kind: str) -> tuple[int, bool] | None:
    wp = _wpctl_read(_SINK if kind == "sink" else _SOURCE) if proc.which("wpctl") else None
    if wp is not None:
        return wp
    return _pactl_read(kind) if proc.which("pactl") else None


def volume() -> tuple[int, bool] | None:
    """(percent, muted) of the sound output, or None when it can't be read."""
    return _read("sink")


def microphone() -> tuple[int, bool] | None:
    """(percent, muted) of the sound input, or None when it can't be read."""
    return _read("source")


def _write_sink(wpctl: list[str], pactl: list[str]) -> proc.Result:
    """Run the change with wpctl, or with pactl when wpctl is missing or can't reach a server."""
    last = proc.Result(127, err="no sound program")
    for program, argv in (("wpctl", wpctl), ("pactl", pactl)):
        if proc.which(program):
            last = proc.run(argv, timeout=5.0)
            if last.ok:
                return last
    return last


def set_mute(on: bool) -> str:
    """Mute or unmute the output. A whole sentence; one in parentheses did not happen."""
    word = "on" if on else "off"
    done = _write_sink(["wpctl", "set-mute", _SINK, "1" if on else "0"],
                       ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1" if on else "0"])
    if not done.ok:
        return f"(I couldn't change the sound: {done.why.rstrip('.')}.)"
    now = settle(volume, lambda v: v is not None and v[1] == on)
    if now is None:
        return f"(I asked for mute to be turned {word}, but I couldn't check that it changed.)"
    if now[1] != on:
        return f"(I asked for mute to be turned {word}, but it still looks {'off' if on else 'on'}.)"
    return f"Mute turned {word}."


def _set_volume(percent: int) -> str:
    done = _write_sink(["wpctl", "set-volume", "-l", "1.0", _SINK, f"{percent / 100:.2f}"],
                       ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{percent}%"])
    if not done.ok:
        return f"(I couldn't change the volume: {done.why.rstrip('.')}.)"
    now = settle(volume, lambda v: v is not None and abs(v[0] - percent) <= 1)
    if now is None:
        return f"(I asked for the volume to be {percent}%, but I couldn't read it back.)"
    if abs(now[0] - percent) > 1:
        return f"(I asked for the volume to be {percent}%, but it reads {now[0]}%.)"
    said = f"Volume set to {now[0]}%."
    return said + " The sound is muted, so it stays silent until it is unmuted." if now[1] else said


# -- brightness -----------------------------------------------------------------------

def _number(path: Path) -> int | None:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def _panel() -> tuple[str, int] | None:
    """(name, max_brightness) of the screen backlight to use. A firmware control is the one the
    desktop's own keys use, then a platform one; a raw one is the last choice."""
    try:
        found = sorted(BACKLIGHT.iterdir())
    except OSError:
        return None
    best = None
    for device in found:
        top = _number(device / "max_brightness")
        if not top or top <= 0:
            continue
        try:
            kind = (device / "type").read_text().strip()
        except OSError:
            kind = ""
        rank = {"firmware": 0, "platform": 1}.get(kind, 2)
        if best is None or rank < best[0]:
            best = (rank, device.name, top)
    return None if best is None else (best[1], best[2])


def _brightness_now(name: str, top: int) -> int | None:
    now = _number(BACKLIGHT / name / "brightness")
    return None if now is None else round(now * 100 / top)


def brightness_reason() -> str:
    if _panel() is None:
        return _NO_SCREEN
    if proc.which("brightnessctl") or bus.has_name(_LOGIND, "system"):
        return ""
    return "Harbor needs systemd-logind or the brightnessctl program to change the screen brightness."


def available() -> dict[str, str]:
    return {"volume": audio_reason(), "brightness": brightness_reason()}


def _brightness_report(asked: int, got: int | None) -> str:
    if got is None:
        return f"(I asked for the brightness to be {asked}%, but I couldn't read it back.)"
    if abs(got - asked) > 2:
        return f"(I asked for the brightness to be {asked}%, but it reads {got}%.)"
    return f"Brightness set to {got}%."


def _brightnessctl(percent: int) -> str:
    """The fallback: with -m the program prints the state it ended at, "name,class,raw,NN%,max"."""
    done = proc.run(["brightnessctl", "-m", "-c", "backlight", "set", f"{percent}%"], timeout=5.0)
    if not done.ok:
        return f"(I couldn't change the brightness: {done.why.rstrip('.')}.)"
    found = re.search(r",(\d+)%", done.out)
    return _brightness_report(percent, int(found.group(1)) if found else None)


def _set_brightness(percent: int) -> str:
    name, top = _panel()
    try:
        with bus.connect("system") as system:
            system.call(_LOGIND, "/org/freedesktop/login1/session/auto",
                        "org.freedesktop.login1.Session", "SetBrightness", "ssu",
                        ("backlight", name, round(percent * top / 100)))
    except BusError as exc:
        # Refused here (a remote login, a session that is not on the seat): the other program
        # has its own way to get permission.
        if proc.which("brightnessctl"):
            return _brightnessctl(percent)
        return f"(I couldn't change the brightness: {exc.message.rstrip('.')}.)"
    got = settle(lambda: _brightness_now(name, top),
                 lambda v: v is not None and abs(v - percent) <= 2)
    return _brightness_report(percent, got)


def set_level(setting: str, percent) -> str:
    kind = str(setting or "").strip().lower()
    if kind not in ("volume", "brightness"):
        return "(error: I can set the volume or the brightness. Use set_level with one of those.)"
    try:
        asked = int(percent)
    except (TypeError, ValueError):
        return "(The level must be a whole number from 0 to 100.)"
    if not 0 <= asked <= 100:
        return f"(The level must be from 0 to 100, so I did not change the {kind}.)"
    if kind == "volume":
        reason = audio_reason()
        return f"({reason})" if reason else _set_volume(asked)
    if asked < LOW_BRIGHTNESS and not LOW_BRIGHTNESS_ASKS:
        return ("(A screen this dark can be hard to see again, and Harbor can't ask you first yet, "
                "so I did not change the brightness.)")
    reason = brightness_reason()
    return f"({reason})" if reason else _set_brightness(asked)
