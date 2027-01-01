"""Windows, spaces, and switching between what's running.

These drive the Accessibility API through System Events, which is why they all
share one permission story: the first call fails with error -1719 until Harbor is
granted Accessibility access. Every tool here detects that specific code and
says which checkbox to tick, rather than reporting "unknown error" for the one
failure that is entirely fixable by the user.

`window_control` is one tool with an action enum rather than five (close,
minimize, maximize, fullscreen, tile). Same reasoning as `toggle_setting`:
five schemas differing only by a verb are what a small model picks wrong from,
and each costs tokens in every menu it appears in.
"""
from __future__ import annotations

import platform
import subprocess

from service import hostplatform
from service.tools.registry import register

_TIMEOUT = 20


def _osa(script: str) -> subprocess.CompletedProcess:
    argv = ["osascript", "-e", script]
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=_TIMEOUT)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            argv, 124, "", f"the app did not answer within {_TIMEOUT} seconds")


def _as_str(value: str) -> str:
    """AppleScript string literal — double quotes with backslash escapes.
    (See apps._as_str for the incident behind not using shlex.quote here.)"""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _accessibility_names(mac_version: str | None = None) -> tuple[str, str]:
    """The Accessibility / System & App Protection Override permission's name
    in a sentence, and its pane's name.

    macOS 26 and before: "Accessibility". macOS 27.0 to 27.2: renamed "Device
    Control and Data Access" (the same switch). macOS 27.3 and later:
    `Privacy_Accessibility` opens "System & App Protection Override" (while
    "Accessibility" moved to assistive-tech-only `Privacy_AccessibilityApps`).
    The app says the same (PrivacyNames.swift, which tests pin).
    """
    version = platform.mac_ver()[0] if mac_version is None else mac_version
    parts = (version or "0").split(".")
    try:
        major = int(parts[0])
        minor = int(parts[1]) if len(parts) > 1 else 0
    except ValueError:
        major, minor = 0, 0
    if major == 27 and minor < 3:
        return ("Device Control and Data Access (called Accessibility before macOS 27)",
                "Device Control and Data Access")
    if major > 27 or (major == 27 and minor >= 3):
        return ("System & App Protection Override (formerly Accessibility)",
                "System & App Protection Override")
    return "Accessibility access", "Accessibility"


def _guard(p: subprocess.CompletedProcess) -> str | None:
    if p.returncode == 0:
        return None
    msg = (p.stderr or "").strip()
    if "-1719" in msg or "assistive" in msg.lower() or "not allowed" in msg.lower():
        sentence, pane = _accessibility_names()
        return (f"(Harbor needs {sentence} to control windows. Grant it in "
                f"System Settings > Privacy & Security > {pane}, then try again.)")
    if "-1728" in msg:
        return "(That app has no window open right now.)"
    return f"(error: {msg or 'unknown error'})"


@register(
    "list_running_apps",
    "List the applications currently running and which one is in front. Use "
    "this to answer 'what do I have open' or before switching to something.",
    {"type": "object", "properties": {}},
    # Only reads process names, so it runs in view-only mode too (2026-10-29
    # Ask eval: as app_control, "what do I have open" was denied there).
    category="system_read",
    aliases=["what do I have open", "what's running right now",
             "which programs are running right now", "what am I looking at",
             "show me everything that's open"],
)
def list_running_apps() -> str:
    p = _osa('tell application "System Events" to get the name of every '
             'application process whose background only is false')
    if (e := _guard(p)) is not None:
        return e
    names = sorted(n.strip() for n in p.stdout.split(",") if n.strip())
    if not names:
        return "Nothing is running."
    f = _osa('tell application "System Events" to get the name of the first '
             'application process whose frontmost is true')
    front = f.stdout.strip() if f.returncode == 0 else ""
    listed = ", ".join(names)
    return f"{len(names)} apps open: {listed}." + (f" Frontmost: {front}." if front else "")


def _tile_script(target: str, action: str) -> str:
    """Moves the window to the left or right half of its screen's visible frame,
    or for "zoom" to all of it."""
    x_expr = "vx" if action in ("left", "zoom") else "vx + vw / 2"
    w_expr = "vw" if action == "zoom" else "vw / 2"
    return (
        'use framework "AppKit"\n'
        'use scripting additions\n'
        'tell application "System Events"\n'
        f'  set win to front window of {target}\n'
        '  set {wx, wy} to position of win\n'
        '  set {ww, wh} to size of win\n'
        'end tell\n'
        'set cx to wx + ww / 2\n'
        'set cy to wy + wh / 2\n'
        'try\n'
        '  set scrs to current application\'s NSScreen\'s screens()\n'
        '  set primaryH to item 2 of item 2 of ((scrs\'s objectAtIndex:0)\'s frame() as list)\n'
        '  set chosen to (scrs\'s objectAtIndex:0)\n'
        '  repeat with i from 0 to ((scrs\'s |count|()) - 1)\n'
        '    set s to (scrs\'s objectAtIndex:i)\n'
        '    set f to s\'s frame() as list\n'
        '    set fx to item 1 of item 1 of f\n'
        '    set fw to item 1 of item 2 of f\n'
        '    set fh to item 2 of item 2 of f\n'
        '    set axTop to primaryH - ((item 2 of item 1 of f) + fh)\n'
        '    if cx >= fx and cx < fx + fw and cy >= axTop and cy < axTop + fh then\n'
        '      set chosen to s\n'
        '      exit repeat\n'
        '    end if\n'
        '  end repeat\n'
        '  set v to chosen\'s visibleFrame() as list\n'
        '  set vx to item 1 of item 1 of v\n'
        '  set vw to item 1 of item 2 of v\n'
        '  set vh to item 2 of item 2 of v\n'
        '  set vy to primaryH - ((item 2 of item 1 of v) + vh)\n'
        'on error\n'
        '  tell application "Finder" to set screenBounds to bounds of window of desktop\n'
        '  set vx to 0\n'
        '  set vw to item 3 of screenBounds\n'
        '  set vy to 25\n'
        '  set vh to (item 4 of screenBounds) - 25\n'
        'end try\n'
        'tell application "System Events"\n'
        f'  set position of win to {{{x_expr}, vy}}\n'
        f'  set size of win to {{{w_expr}, vh}}\n'
        'end tell')


@register(
    "window_control",
    "Act on the frontmost window: close, minimize, zoom (maximize), enter or "
    "exit full screen, or tile it to the left or right half of the screen.",
    {
        "type": "object",
        "properties": {
            "action": {"type": "string",
                       "enum": ["close", "minimize", "zoom", "fullscreen",
                                "exit_fullscreen", "left", "right"],
                       "description": "What to do with the front window."},
            "app": {"type": "string",
                    "description": "Optional app name. Defaults to whatever is frontmost."},
        },
        "required": ["action"],
    },
    category="app_control",
    aliases=["close this window", "minimize that", "make this full screen",
             "snap this to the left half", "put these side by side",
             "get this window out of my way", "maximize the window"],
)
def window_control(action: str, app: str = "") -> str:
    action = (action or "").strip().lower()
    valid = {"close", "minimize", "zoom", "fullscreen", "exit_fullscreen",
             "left", "right"}
    if action not in valid:
        return f"(error: unknown action {action!r}. Use one of: {', '.join(sorted(valid))}.)"

    target = (f"process {_as_str(app.strip())}" if app.strip()
              else "(first application process whose frontmost is true)")

    if action in ("left", "right", "zoom"):
        # Tiling has no AppleScript verb; it is a position+size write on the
        # window. The target is the VISIBLE frame of the screen the window is
        # on (menu bar, notch and Dock already excluded, any monitor), not a
        # fixed menu-bar height on the main display. Cocoa measures y from the
        # bottom of the main screen and System Events from its top, so the
        # script converts. If the screen lookup fails it falls back to the
        # main display's bounds minus a standard menu bar. Zoom is the same
        # write over the whole visible frame: the green title-bar button it
        # used to click enters full screen on most windows instead.
        script = _tile_script(target, action)
        p = _osa(script)
        if (e := _guard(p)) is not None:
            return e
        if action == "zoom":
            return f"Zoomed the {'front' if not app.strip() else app.strip()} window."
        return f"Tiled the window to the {action} half."

    verb = {
        "close": 'click button 1 of front window of {t}',
        "minimize": 'set value of attribute "AXMinimized" of front window of {t} to true',
        "fullscreen": 'set value of attribute "AXFullScreen" of front window of {t} to true',
        "exit_fullscreen": 'set value of attribute "AXFullScreen" of front window of {t} to false',
    }[action]
    p = _osa(f'tell application "System Events"\n  {verb.format(t=target)}\nend tell')
    if (e := _guard(p)) is not None:
        return e
    said = {"close": "Closed", "minimize": "Minimized",
            "fullscreen": "Entered full screen for", "exit_fullscreen": "Exited full screen for"}
    return f"{said[action]} the {'front' if not app.strip() else app.strip()} window."


# The Linux build answers to the same tool names with its own functions and wording. This
# is the last module in service/tools/__init__.py to register one of those tools.
if hostplatform.IS_LINUX:
    from service.linux.desktop import tools as _linux_tools
    _linux_tools.install()
