"""Live check of Harbor's GNOME extension, run by run.sh inside a headless GNOME Shell.

Named check_* because the service's test environment has no GTK or GNOME. Exit 0 when all pass."""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

repo = Path(os.environ.get("HARBOR_REPO") or Path(__file__).resolve().parents[3])
sys.path.insert(0, str(repo / "linux"))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

from harbor_shell.surface import gnome  # noqa: E402

ctx = GLib.MainContext.default()
bus = Gio.bus_get_sync(Gio.BusType.SESSION)
failures: list[str] = []


def spin(until, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        while ctx.iteration(False):
            pass
        if until():
            return True
        time.sleep(0.05)
    return bool(until())


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f": {detail}" if detail and not ok else ""), flush=True)
    if not ok:
        failures.append(name)


def call(path, iface, method, signature=None, *args, reply=None, dest=gnome.SHELL_NAME):
    """Returns (value, error text), spinning the loop so the GTK window keeps answering the shell."""
    box: dict = {}

    def done(conn, res):
        try:
            box["v"] = conn.call_finish(res).unpack()
        except GLib.Error as e:
            box["e"] = e.message

    bus.call(dest, path, iface, method, GLib.Variant(signature, args) if signature else None,
             GLib.VariantType(reply) if reply else None, Gio.DBusCallFlags.NONE, 5000, None, done)
    spin(lambda: box, 8)
    return box.get("v"), box.get("e", "" if "v" in box else "no answer")


def shell_call(method, signature=None, *args, reply=None):
    return call(gnome.SHELL_PATH, gnome.SHELL_IFACE, method, signature, *args, reply=reply)


def windows():
    v, e = call(gnome.WINDOWS_PATH, gnome.WINDOWS_IFACE, "List", reply="(s)")
    return json.loads(v[0]) if v else []


def my_card():
    return next((w for w in windows() if w["title"] == "Harbor card" and w["pid"] == os.getpid()), None)


# The stranger: a process that is not our descendant (double fork, so its parent is init).
def stranger_list() -> str:
    out = Path(os.environ.get("TMPDIR", "/tmp")) / f"stranger-{os.getpid()}.txt"
    out.unlink(missing_ok=True)
    if os.fork() == 0:
        if os.fork() == 0:
            fd = os.open(out, os.O_WRONLY | os.O_CREAT, 0o600)
            os.dup2(fd, 1)
            os.dup2(fd, 2)
            os.execvp("gdbus", ["gdbus", "call", "--session", "--dest", gnome.SHELL_NAME, "--object-path",
                                gnome.WINDOWS_PATH, "--method", f"{gnome.WINDOWS_IFACE}.List"])
        os._exit(0)
    os.wait()
    spin(lambda: out.exists() and out.stat().st_size > 0, 10)
    text = out.read_text() if out.exists() else ""
    out.unlink(missing_ok=True)
    return text


app = Gtk.Application(application_id=gnome.HARBOR_NAME)
holder: dict = {}


def activate(a):
    win = Gtk.Window(application=a, title="Harbor card", decorated=False, default_width=420, default_height=140)
    win.set_child(Gtk.Label(label="Harbor check card"))
    win.present()
    holder["win"] = win


app.connect("activate", activate)
app.register(None)
app.activate()

seen = {"key": [], "button": [], "chosen": [], "changed": []}
ext = gnome.GnomeExtension(
    bus, key=seen["key"].append,
    button=lambda b, m: seen["button"].append((b, m)), chosen=seen["chosen"].append,
    changed=seen["changed"].append,
)

check("the extension's bus name appears", spin(lambda: ext.present, 60), "extension not loaded")
if not ext.present:
    log = Path(os.environ.get("HARBOR_SHELL_LOG", ""))
    print(log.read_text(errors="replace")[-3000:] if log.is_file() else "no shell log")
    sys.exit(1)
check("changed(True) reported", seen["changed"][:1] == [True])
check("the card window is listed", spin(lambda: my_card() is not None, 20))

v, e = shell_call("Version", reply="(i)")
check("Version is 2", v == (2,), e)
v, e = call(gnome.WINDOWS_PATH, gnome.WINDOWS_IFACE, "List", reply="(s)")
check("the owner may list windows", v is not None, e)

denied = stranger_list()
check("a stranger gets AccessDenied", "AccessDenied" in denied, denied[:200])

card = my_card()
check("List reports pid, title and a frame", bool(card) and card["width"] > 0 and card["focused"] in (True, False))
if card:
    v, e = call(gnome.WINDOWS_PATH, gnome.WINDOWS_IFACE, "Act", "(ss)", card["id"], "focus", reply="(bs)")
    check("Act focus on its own window", v is not None and v[0] is True, f"{v} {e}")
    v, e = call(gnome.WINDOWS_PATH, gnome.WINDOWS_IFACE, "Act", "(ss)", card["id"], "nonsense", reply="(bs)")
    check("Act refuses an unknown action", v is not None and v[0] is False, f"{v} {e}")
    v, e = call(gnome.WINDOWS_PATH, gnome.WINDOWS_IFACE, "Act", "(ss)", "0", "close", reply="(bs)")
    check("Act refuses an unknown window", v is not None and v[0] is False, f"{v} {e}")

areas, e = shell_call("WorkAreas", reply="(a(iiii))")
check("WorkAreas lists the virtual monitor", bool(areas and areas[0] and areas[0][0][2] >= 1400), f"{areas} {e}")
v, e = shell_call("FocusedMonitor", reply="(i)")
check("FocusedMonitor answers", v is not None and v[0] >= 0, e)

v, e = shell_call("PlaceCard", "(ib)", 0, True)
check("PlaceCard is accepted", e == "", e)
if areas:
    x0, y0, w0, h0 = areas[0][0]

    def placed():
        c = my_card()
        return bool(c) and c["y"] == y0 and abs(c["x"] - (x0 + (w0 - c["width"]) // 2)) <= 1

    ok = spin(placed, 10)
    c = my_card()
    check("the card is top-centre, against the work area top", ok, f"frame {c} work area {areas[0][0]}")
    first = Path(os.environ.get("HARBOR_SHOT_DIR", ".")) / "card.png"
    try:
        # The shell takes pictures only for the programs it knows, by their bus names.
        Gio.bus_own_name_on_connection(bus, "org.gnome.Screenshot", Gio.BusNameOwnerFlags.NONE, None, None)
        spin(lambda: False, 0.5)
        _v, err = call("/org/gnome/Shell/Screenshot", "org.gnome.Shell.Screenshot", "Screenshot", "(bbs)",
                       False, False, str(first), reply="(bs)")
    except Exception as exc:  # restricted on most shells
        err = str(exc)
    print("screenshot:", "saved" if first.exists() else f"skipped ({(err or 'not allowed')[:80]})")

for kind, count in (("due", 3), ("recording", 0), ("downloading", 0), ("none", 0)):
    ext.set_status(kind, count, 0.4, f"{kind} {count}")
v, e = shell_call("SetStatus", "(sids)", "working", 0, 0.0, "Working")
check("SetStatus is accepted", e == "", e)
v, e = shell_call("GrabKeys", "(b)", True)
check("GrabKeys is accepted", e == "", e)
v, e = shell_call("GrabKeys", "(b)", False)
check("GrabKeys off is accepted", e == "", e)


def in_shell(code: str):
    """Runs a line inside the shell, which run.sh starts with that allowed. Only a test may."""
    v, e = call("/org/gnome/Shell", "org.gnome.Shell", "Eval", "(s)", code, reply="(bs)", dest="org.gnome.Shell")
    if not v or not v[0]:
        return f"could not run in the shell: {v} {e}"
    return json.loads(v[1]) if v[1] else None


made = in_shell("""(() => {
    const {Clutter, GLib} = imports.gi;
    const seat = Clutter.get_default_backend().get_default_seat();
    const finger = seat.create_virtual_device(Clutter.InputDeviceType.TOUCHSCREEN_DEVICE);
    const mouse = seat.create_virtual_device(Clutter.InputDeviceType.POINTER_DEVICE);
    const now = () => GLib.get_monotonic_time();
    const button = () => Main.panel.statusArea['harbor-assistant'];
    const where = () => {
        const b = button();
        const [x, y] = b.get_transformed_position(), [w, h] = b.get_transformed_size();
        return [x + w / 2, y + h / 2];
    };
    globalThis.harborTest = {
        down: () => finger.notify_touch_down(now(), 0, ...where()),
        slide: () => finger.notify_touch_motion(now(), 0, 300, 600),
        up: () => finger.notify_touch_up(now(), 0),
        // A person's press comes after the pointer has been over the button for a while; a press sent
        // with the move can arrive before the shell has the pointer there, and go to whatever was under it.
        move: () => mouse.notify_absolute_motion(now(), ...where()),
        rest: () => mouse.notify_absolute_motion(now(), 300, 600),
        over: () => {
            const [x, y] = global.get_pointer();
            let actor = global.stage.get_actor_at_pos(Clutter.PickMode.REACTIVE, x, y);
            const found = actor;
            while (actor && actor !== button())
                actor = actor.get_parent();
            return actor ? true : `the pointer is at ${x}, ${y} over ${found}`;
        },
        click: n => {
            mouse.notify_button(now(), n, Clutter.ButtonState.PRESSED);
            mouse.notify_button(now(), n, Clutter.ButtonState.RELEASED);
        },
    };
    return true;
})()""")
check("a finger and a mouse can be pretended", made is True, made)
# A new pretend mouse can lose its first move on GNOME 50, so it makes one, away from the button,
# before any check depends on where it is.
in_shell("(() => { harborTest.rest(); return true; })()")


def press(*buttons):
    """Moves the pointer onto Harbor's button until the shell has it there, then presses each.

    On GNOME 50 a new pretend mouse's first move can be lost outright: the shell kept the pointer
    over Activities for 3 s after it. So the move is sent again until the shell's own pick finds
    the button, and how many moves it took is printed."""
    where, moves = [], 0
    for _ in range(12):
        in_shell("(() => { harborTest.move(); return true; })()")
        moves += 1
        if spin(lambda: where.append(in_shell("harborTest.over()")) or where[-1] is True, 0.25):
            break
    print(f"     the pointer took {moves} move(s) to reach the button", flush=True)
    if where[-1] is not True:
        check("the pointer reaches the button", False, where[-1:])
    does(*(f"click({n})" for n in buttons))


def does(*steps, wait=0.15):
    for step in steps:
        got = in_shell(f"(() => {{ harborTest.{step}; return true; }})()")
        if got is not True:
            print(f"  {step}: {got}", flush=True)
        spin(lambda: False, wait)


def rows():
    return in_shell("Main.panel.menuManager.activeMenu ? Main.panel.menuManager.activeMenu._getMenuItems()"
                    ".map(i => i.label ? i.label.text : '') : []")


seen["button"].clear()
does("down()", "up()")
check("a tap on the button is a click", spin(lambda: [b for b, _ in seen["button"]] == [1], 3), seen["button"])
does("down()", "slide()", "up()")
spin(lambda: False, 0.7)
check("a finger that slides off it is not", len(seen["button"]) == 1, seen["button"])
press(3)
check("without a menu, a right press is told to Harbor", spin(lambda: seen["button"][1:] and seen["button"][1][0] == 3, 3),
      seen["button"])
seen["button"].clear()

ext.set_menu([("ask", "Ask Harbor"), ("", ""), ("quit", "Quit Harbor")])
press(3)
check("a right press opens its menu", spin(lambda: rows() == ["Ask Harbor", "", "Quit Harbor"], 3), rows())
picture = Path(os.environ.get("HARBOR_SHOT_DIR", ".")) / "button-menu.png"
call("/org/gnome/Shell/Screenshot", "org.gnome.Shell.Screenshot", "Screenshot", "(bbs)", False, False, str(picture), reply="(bs)")
ext.set_menu([("quit", "Quit Harbor"), ("", ""), ("restart", "Start Harbor again")])
spin(lambda: False, 1)
check("new rows wait while the menu is open", rows() == ["Ask Harbor", "", "Quit Harbor"], rows())
in_shell("Main.panel.menuManager.activeMenu._getMenuItems()[2].activate(null), true")
check("choosing a row tells Harbor which", spin(lambda: seen["chosen"] == ["quit"], 3), seen["chosen"])
check("and closes the menu", spin(lambda: rows() == [], 3), rows())
check("a right press is no click then", seen["button"] == [], seen["button"])
spin(lambda: False, 0.5)
does("down()", wait=0.9)
check("holding a finger on it opens the menu too, with the new rows",
      spin(lambda: rows() == ["Quit Harbor", "", "Start Harbor again"], 3), rows())
does("up()")
check("and lifting it is no click", seen["button"] == [], seen["button"])
ext.set_menu([])
check("an empty menu closes", spin(lambda: rows() == [], 3), rows())
press(1, 2)
check("the left and middle buttons still click", spin(lambda: [b for b, _ in seen["button"]] == [1, 2], 3), seen["button"])

v, e = shell_call("ClearCard")
check("ClearCard is accepted", e == "", e)

state = gnome.extension_state(os.environ["HOME"], [], enabled=([gnome.UUID], [], True),
                              environ={"XDG_CURRENT_DESKTOP": "GNOME"})
check("extension_state sees it installed", state["installed"] and state["offered"], str(state))

spin(lambda: False, 1.0)
log = Path(os.environ.get("HARBOR_SHELL_LOG", ""))
text = log.read_text(errors="replace") if log.is_file() else ""
bad = [ln for ln in text.splitlines() if re.search(r"harbor", ln, re.I) and re.search(r"JS ERROR|error|Failed", ln, re.I)]
check("no error lines from the extension in the shell's log", not bad, "\n".join(bad[:10]))

ext.close()
print(f"{len(failures)} failed" if failures else "all passed")
sys.exit(1 if failures else 0)
