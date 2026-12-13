"""Pictures of the screen: saved to a file (screen_capture) or kept for a moment to show the
model ("Look"), with the rules that keep a password manager out of them.

The way a picture is taken follows what the desktop offers: grim on a wlroots compositor, a
small X11 helper on X11, and everywhere else the desktop's own Screenshot portal.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import stat
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse

from service.linux import bus
from service.linux.bus import BusError
from service.linux.desktop import folders, power, private_apps, proc, wayland_globals, windows
from service.linux.desktop import session as sessions
from service.linux.desktop.windows.base import Window, WindowError

REGIONS = ("screen", "window", "selection")
CANCELLED = "Screenshot cancelled — nothing was saved."
MAX_PNG = 100 * 1024 * 1024
LOOK_SECONDS = 600
# X11 can still give a picture of a window behind the lock screen.
LOCKED = "The screen is locked, so Harbor didn't take a picture."
UNLISTED = ("Harbor can't tell whether a password manager is showing on this desktop, so look at "
            "the picture before Harbor reads it.")
CHOSEN = ("You pick the window in your desktop's own dialog, which may also let you take the "
          "whole screen. Look at the picture before Harbor reads it.")

_PNG = b"\x89PNG\r\n\x1a\n"
_IFACE = "org.freedesktop.portal.Screenshot"
_COPY_PROTOCOLS = {"zwlr_screencopy_manager_v1", "ext_image_copy_capture_manager_v1"}
_X11_HELPER = Path(__file__).parent / "windows" / "x11_helper.py"
_X11_PICKERS = (("maim", ["maim", "-s"]), ("scrot", ["scrot", "-s"]), ("import", ["import"]))
_GEOMETRY = re.compile(r"^-?\d+,-?\d+ \d+x\d+$")
_X11_ID = re.compile(r"^(0x[0-9a-fA-F]+|\d+)$")
_LOOK_NAME = re.compile(r"^look-[0-9a-f]{32}\.png$")


class _Failure(Exception):
    """A picture that was not taken; the message is a whole sentence."""


class _Cancelled(Exception):
    """The person backed out of the picker."""


@dataclass(frozen=True)
class Look:
    image: str = ""             # path of the picture, in the private folder
    label: str = ""             # what it shows: an app's name, "Screen", "Selected area"
    warning: str = ""
    blocked: str = ""           # a whole sentence: nothing was captured
    must_confirm: bool = False  # the person must see the picture before it is read


# -- how a picture is taken ----------------------------------------------------------

def _portal(session, need: str) -> str:
    if bus.portal_version(_IFACE) > 0:
        return "portal"
    raise _Failure(need or ("Harbor needs the xdg-desktop-portal screenshot service to take "
                            f"screenshots on {session.name}."))


def _plan(region: str, session) -> str:
    """"grim", "x11", "x11-pick" or "portal"; _Failure with what is missing."""
    if not session.graphical:
        raise _Failure("Harbor is not running inside a desktop session, so it can't take screenshots.")
    name = session.name
    if session.wayland:
        if not wayland_globals.names() & _COPY_PROTOCOLS:
            return _portal(session, "")
        if not proc.which("grim"):
            return _portal(session, f"Harbor needs the grim package to take screenshots on {name}.")
        if region == "selection" and not proc.which("slurp"):
            return _portal(session, f"Harbor needs the slurp package to pick part of the screen on {name}.")
        if region == "window" and (why := windows.reason()):
            return _portal(session, why)
        return "grim"
    if region == "selection":
        if any(proc.which(program) for program, _ in _X11_PICKERS):
            return "x11-pick"
        return _portal(session, f"Harbor needs the maim package to pick part of the screen on {name}.")
    if not _X11_HELPER.is_file():
        return _portal(session, "")
    if region == "window" and (why := windows.reason()):
        return _portal(session, why)
    return "x11"


def _listed() -> list[Window] | None:
    """Every window, or None where this desktop can't say."""
    try:
        return windows.backend().list()
    except (WindowError, OSError):
        return None
    except Exception:  # noqa: BLE001 - a backend's surprise must not stop a screenshot
        return None


def _is_png(path: Path) -> bool:
    try:
        with open(path, "rb") as file:
            return file.read(8) == _PNG and path.stat().st_size <= MAX_PNG
    except OSError:
        return False


def _grim(region: str, dest: Path, target: Window | None) -> None:
    argv = ["grim"]
    geometry = ""
    if region == "selection":
        picked = proc.run(["slurp"], timeout=120)
        if picked.code in (124, 127):
            raise _Failure(f"Harbor couldn't start the area picker: {picked.why}")
        if not picked.ok:
            raise _Cancelled
        geometry = picked.out.strip()
    elif region == "window" and target is not None:
        geometry = f"{target.x},{target.y} {target.width}x{target.height}"
    if geometry:
        if not _GEOMETRY.match(geometry):
            raise _Failure("The desktop gave an area Harbor couldn't read, so nothing was saved.")
        argv += ["-g", geometry]
    done = proc.run([*argv, str(dest)], timeout=30)
    if not done.ok:
        raise _Failure(f"The screenshot program failed: {private_apps.plain(done.why)}")


def _x11(region: str, dest: Path, target: Window | None) -> None:
    what = "root"
    if region == "window" and target is not None:
        what = target.id
        if not _X11_ID.match(what):
            raise _Failure("The window's number wasn't one Harbor could use, so nothing was saved.")
    done = proc.run([sys.executable, "-I", str(_X11_HELPER), "grab", what, str(dest)], timeout=30,
                    clean_env=proc.helper_env())
    try:
        answer = json.loads(done.out)
    except ValueError:
        answer = {}
    if not (done.ok and isinstance(answer, dict) and answer.get("ok") is True):
        why = answer.get("error") if isinstance(answer, dict) else ""
        raise _Failure("The screenshot failed" + (f": {private_apps.plain(str(why))}" if why else "."))


def _x11_pick(dest: Path) -> None:
    program, argv = next((p, a) for p, a in _X11_PICKERS if proc.which(p))
    done = proc.run([*argv, str(dest)], timeout=120)
    if done.code in (124, 127):
        raise _Failure(f"Harbor couldn't run {program}: {private_apps.plain(done.why)}")
    if not done.ok or not dest.exists():
        raise _Cancelled


def _owned(info: os.stat_result) -> bool:
    return info.st_uid == os.getuid()


def _portal_file(uri: object, dest: Path) -> str:
    """Copy the portal's picture to `dest` and delete the portal's own copy. Returns a note
    for the person when that copy could not be deleted. Only a regular PNG this user owns."""
    unsafe = _Failure("The desktop's screenshot file wasn't one Harbor could safely use, so "
                      "nothing was saved.")
    parsed = urlparse(uri) if isinstance(uri, str) else None
    if parsed is None or parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
        raise unsafe
    path = unquote(parsed.path)
    if not os.path.isabs(path) or "\0" in path:
        raise unsafe
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        raise unsafe from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not _owned(info) or info.st_size > MAX_PNG:
            raise unsafe
        with os.fdopen(fd, "rb") as file:
            fd = -1
            data = file.read(MAX_PNG + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(data) > MAX_PNG or not data.startswith(_PNG):
        raise unsafe
    out = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(out, "wb") as file:
        file.write(data)
    try:
        now = os.lstat(path)
        if (now.st_dev, now.st_ino) != (info.st_dev, info.st_ino):
            raise OSError("the file changed")
        os.unlink(path)
    except OSError:
        return f"Harbor couldn't delete the desktop's own copy of the picture at {private_apps.plain(path)}."
    return ""


def _portal_take(region: str, dest: Path) -> str:
    interactive = region != "screen"
    options = {"interactive": ("b", interactive), "modal": ("b", True)}
    try:
        with bus.connect() as session_bus:
            version = int(session_bus.portal_get(_IFACE, "version"))
            if version >= 3:
                try:
                    offered = int(session_bus.portal_get(_IFACE, "AvailableTargets"))
                except (BusError, TypeError, ValueError):
                    offered = 0
                wanted = {"screen": 1, "window": 2, "selection": 4}[region]
                if offered & wanted:
                    options["target"] = ("u", wanted)
            response, results = session_bus.portal(_IFACE, "Screenshot", "s", ("",), options,
                                                   120 if interactive else 30)
    except TimeoutError:
        raise _Failure("Nobody answered the desktop's screenshot dialog in time, so nothing was saved.") from None
    except BusError as exc:
        raise _Failure(f"The desktop's screenshot service failed: {private_apps.plain(exc.message)}") from None
    if response == 1:
        raise _Cancelled
    if response != 0:
        raise _Failure("The desktop's screenshot service couldn't take the picture.")
    return _portal_file(results.get("uri"), dest)


def _take(route: str, region: str, dest: Path, target: Window | None) -> str:
    """Take one picture into `dest`. Returns a note to pass on, usually ""."""
    note = ""
    if route == "grim":
        _grim(region, dest, target)
    elif route == "x11":
        _x11(region, dest, target)
    elif route == "x11-pick":
        _x11_pick(dest)
    else:
        note = _portal_take(region, dest)
    if not _is_png(dest):
        raise _Failure("The screenshot program finished, but no picture came out.")
    return note


def _aim(route: str, region: str, found: list[Window] | None) -> Window | None:
    """The window a picture of "the window" is of, where Harbor picks it (the front one)."""
    if region != "window" or route == "portal":
        return None
    target = windows.front(found or [])
    if target is None:
        raise _Failure("No app has a window open right now.")
    return target


def _overlapping(found: list[Window], target: Window) -> list[Window]:
    """The windows that are on top of or under part of `target`'s rectangle, which a picture
    of that rectangle holds too. A window whose place is unknown counts."""
    def meets(other: Window) -> bool:
        if not (other.width and other.height and target.width and target.height):
            return True
        return (other.x < target.x + target.width and target.x < other.x + other.width
                and other.y < target.y + target.height and target.y < other.y + other.height)
    return [w for w in found if w.id != target.id and w.visible and not w.minimized
            and not w.harbor and meets(w)]


def _check(found: list[Window] | None, region: str, target: Window | None, route: str):
    """The privacy verdict for this picture. Where Harbor takes a window's picture it is a
    rectangle of the screen, so a window lying over the target is in it too. A window picked
    in the desktop's own dialog is judged by nobody: the dialog may offer the whole screen."""
    if found is None or (region == "window" and route == "portal"):
        return private_apps.Verdict()
    if target is None:
        return private_apps.verdict(found, None)
    own = private_apps.verdict([target], target)
    if own.blocked:
        return own
    over = private_apps.verdict(_overlapping(found, target), None)
    if over.blocked:
        return over
    return private_apps.Verdict(warning=" ".join(dict.fromkeys(w for w in (own.warning, over.warning) if w)))


def _blocked_now(region: str, target: Window | None, route: str) -> str:
    """Why this picture must not be kept, judged on the windows as they are now: the person
    may have taken a while in the picker, and a window may have come up."""
    if power.screen_locked():
        return LOCKED
    again = _listed()
    if again is None:
        return ""
    if target is not None:
        target = next((w for w in again if w.id == target.id), target)
    return _check(again, region, target, route).blocked


# -- screen_capture ------------------------------------------------------------------

def _pictures() -> Path:
    """The Pictures folder when it is there; never made, so the home folder otherwise."""
    found = folders.folder("pictures")
    return found if found is not None and found.is_dir() else Path.home()


def _destination(path: str) -> tuple[Path, str, bool]:
    """(folder, file name, whether the person named the file)."""
    stamp = f"screenshot-{time.strftime('%Y%m%d-%H%M%S')}.png"
    given = (path or "").strip()
    if not given:
        return _pictures(), stamp, False
    out = Path(given).expanduser()
    if not out.is_absolute():
        out = _pictures() / out
    if given.endswith("/") or out.is_dir():
        return out, stamp, False
    name = out.name if out.suffix.lower() == ".png" else out.name + ".png"
    return out.parent, name, True


def _save(tmp: Path, folder: Path, name: str, named: bool) -> Path:
    """Write the picture without replacing any file, readable only by this person (it may
    show anything on screen), in a folder that is already there."""
    if not folder.is_dir():
        raise _Failure(f"There is no folder at {private_apps.plain(str(folder))}, so Harbor didn't "
                       "save the screenshot. Choose a folder that's there.")
    data = tmp.read_bytes()
    stem, ext = name[:-4], name[-4:]
    for attempt in range(100):
        candidate = folder / (name if attempt == 0 else f"{stem}-{attempt}{ext}")
        try:
            fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        except FileExistsError:
            if named:
                raise _Failure(f"There is already a file named {private_apps.plain(name)} there, "
                               "so Harbor didn't replace it.") from None
            continue
        try:
            with os.fdopen(fd, "wb") as file:
                file.write(data)
        except OSError:
            candidate.unlink(missing_ok=True)
            raise
        return candidate
    raise _Failure("Harbor couldn't find a free file name for the screenshot.")


def capture(region: str = "screen", path: str = "") -> str:
    """The screen_capture tool: save a picture and say where."""
    region = (region or "screen").strip().lower()
    if region not in REGIONS:
        return f"(error: unknown region {region!r}. Use screen, window, or selection.)"
    tmp = None
    try:
        session = sessions.detect()
        folder, name, named = _destination(path)
        if not folder.is_dir():
            _save(Path(), folder, name, named)                 # says so before any picture
        if named and (folder / name).exists():
            raise _Failure(f"There is already a file named {private_apps.plain(name)} there, "
                           "so Harbor didn't replace it.")
        route = _plan(region, session)
        if power.screen_locked():
            raise _Failure(LOCKED)
        found = _listed()
        target = _aim(route, region, found)
        verdict = _check(found, region, target, route)
        if verdict.blocked:
            raise _Failure(verdict.blocked)
        tmp = sessions.private_dir() / f"capture-{secrets.token_hex(16)}.png"
        note = _take(route, region, tmp, target)
        if blocked := _blocked_now(region, target, route):
            raise _Failure(blocked)
        saved = _save(tmp, folder, name, named)
        kb = saved.stat().st_size / 1024
        return " ".join(part for part in (
            f"Saved {saved.name} to {saved.parent} ({kb:.0f}KB).", verdict.warning, note) if part)
    except _Cancelled:
        return CANCELLED
    except _Failure as exc:
        return f"({exc})"
    except OSError:
        return "(Harbor couldn't save the screenshot.)"
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


# -- Look ----------------------------------------------------------------------------

def _clean_old(folder: Path) -> None:
    cutoff = time.time() - LOOK_SECONDS
    for old in folder.glob("look-*.png"):
        try:
            if _LOOK_NAME.match(old.name) and old.lstat().st_mtime < cutoff:
                old.unlink()
        except OSError:
            continue


def discard(path: str) -> bool:
    """Delete one of our own look pictures, and nothing else."""
    try:
        target = Path(path)
        if target.parent != sessions.private_dir() or not _LOOK_NAME.match(target.name):
            return False
        target.unlink()
        return True
    except (OSError, TypeError, ValueError):
        return False


def look(region: str = "screen") -> Look:
    """Take a picture for the model to read. Never raises."""
    region = (region or "screen").strip().lower()
    if region not in REGIONS:
        return Look(blocked="Harbor can look at the screen, a window or a selected area.")
    dest = None
    try:
        folder = sessions.private_dir()
        _clean_old(folder)
        route = _plan(region, sessions.detect())
        if power.screen_locked():
            return Look(blocked=LOCKED)
        found = _listed()
        target = _aim(route, region, found)
        verdict = _check(found, region, target, route)
        if verdict.blocked:
            return Look(blocked=verdict.blocked)
        dest = folder / f"look-{secrets.token_hex(16)}.png"
        note = _take(route, region, dest, target)
        if blocked := _blocked_now(region, target, route):
            discard(str(dest))
            return Look(blocked=blocked)
    except _Cancelled:
        return Look(blocked="Nothing was picked, so Harbor didn't look.")
    except _Failure as exc:
        if dest is not None:
            dest.unlink(missing_ok=True)
        return Look(blocked=str(exc))
    except OSError:
        if dest is not None:
            dest.unlink(missing_ok=True)
        return Look(blocked="Harbor couldn't take the picture.")
    unlisted = found is None and region != "window"
    chosen = region == "window" and route == "portal"
    warnings = [verdict.warning, UNLISTED if unlisted else "", CHOSEN if chosen else "", note]
    label = (private_apps.name_of(target) if target is not None else
             {"screen": "Screen", "window": "Window", "selection": "Selected area"}[region])
    return Look(image=str(dest), label=label, warning=" ".join(w for w in warnings if w),
                must_confirm=unlisted or chosen or bool(verdict.warning))


def available() -> dict[str, str]:
    """{tool: reason it can't work, or ""} for screen_capture and look."""
    try:
        _plan("screen", sessions.detect())
        reason = ""
    except _Failure as exc:
        reason = str(exc)
    shown = reason
    if not shown:
        try:
            sessions.private_dir()
        except OSError:
            shown = "Harbor has no private folder to keep a picture in on this desktop."
    return {"screen_capture": reason, "look": shown}
