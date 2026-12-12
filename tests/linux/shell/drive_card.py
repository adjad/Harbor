"""Uses the real card the way a person does: it opens, answers, asks before it acts, and closes.

    python3 tests/linux/shell/drive_card.py --rung window --keys wtype --shot 'grim {}' --out shots

Everything is real but the service (fake_service.py) and the person. `--keys` is the program that
presses keys on this display; without one the same steps are made from inside. Exit 0 when all pass.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import traceback
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "linux"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

parser = argparse.ArgumentParser()
parser.add_argument("--rung", required=True)
parser.add_argument("--keys", default="", choices=["", "xdotool", "wtype"])
parser.add_argument("--shot", default="", help="a command that saves the screen to {}")
parser.add_argument("--out", type=Path, default=Path("shots"))
parser.add_argument("--point", default="", choices=["", "x11", "sway"], help="what moves the pointer here")
parser.add_argument("--aloud", action="store_true", help="read the card as a screen reader does")
parser.add_argument("--suffix", default="", help="added to the pictures' names")
parser.add_argument("--still", action="store_true", help="with the desktop's animations off")
parser.add_argument("--library", default="", help="the folder with Harbor's own gtk4-layer-shell")
options = parser.parse_args()
options.out.mkdir(parents=True, exist_ok=True)

home = tempfile.mkdtemp(prefix="harbor-card-")
os.environ.update(XDG_CONFIG_HOME=home + "/config", XDG_STATE_HOME=home + "/state")

from harbor_shell.surface import layer  # noqa: E402

layer.preload(options.library or None)

from fake_service import FakeService  # noqa: E402
from gi.repository import Gio, GLib, Gtk  # noqa: E402

from harbor_shell.card import ctl  # noqa: E402
from harbor_shell.card.app import APP_ID, App  # noqa: E402
from harbor_shell.card.settings import Settings  # noqa: E402
from harbor_shell.kit import widgets  # noqa: E402
from harbor_shell.pages import Answer, ConfirmCard, PageSpec, discover  # noqa: E402

failures: list[str] = []
service = FakeService()


def check(name: str, ok: object, detail: object = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f": {detail}" if detail and not ok else ""), flush=True)
    if not ok:
        failures.append(name)


def walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from walk(child)
        child = child.get_next_sibling()


def words(widget) -> str:
    return "\n".join(x.get_text() for x in walk(widget) if isinstance(x, Gtk.Label) and x.get_mapped())


def on_screen() -> tuple[bool, object]:
    """Asks sway where an ordinary window is; nothing else can say."""
    if options.rung != "window" or not os.environ.get("SWAYSOCK"):
        return True, ""
    tree = json.loads(subprocess.run(["swaymsg", "-r", "-t", "get_tree"], capture_output=True, check=True).stdout)
    found, left = [], [(tree, None)]
    while left:
        node, screen = left.pop()
        screen = node["rect"] if node.get("type") == "output" else screen
        if node.get("app_id") == "com.harbor.assistant":
            found.append((node["rect"], screen))
        left += [(n, screen) for n in node.get("nodes", []) + node.get("floating_nodes", [])]
    return bool(found) and all(r["y"] >= s["y"] and r["y"] + r["height"] <= s["y"] + s["height"] for r, s in found), found


def strips() -> list:
    """What layer-shell has put on the screen, for a failure's own words."""
    if not os.environ.get("SWAYSOCK"):
        return []
    said = subprocess.run(["swaymsg", "-r", "-t", "get_outputs"], capture_output=True, check=True).stdout
    return [screen.get("layer_shell_surfaces") for screen in json.loads(said)]


def button(widget, title: str):
    return next((b for b in walk(widget) if isinstance(b, Gtk.Button) and b.get_mapped() and (
        getattr(b, "text_label", None) and b.text_label.get_label() == title or b.get_tooltip_text() == title)), None)


def key(name: str) -> None:
    # GTK runs on this thread, so the program that presses the key must not be waited for.
    if options.keys == "xdotool":
        subprocess.Popen(["xdotool", "key", name])
    elif options.keys == "wtype":
        parts = name.split("+")
        held = [a for m in parts[:-1] for a in ("-M", m)]
        # Each wtype is a new keyboard. A key sent before the window has heard of it is lost.
        subprocess.Popen(["wtype", "-s", "250", *held, "-k", parts[-1], *[a for m in parts[:-1] for a in ("-m", m)]])


def type_in(text: str) -> subprocess.Popen:
    return subprocess.Popen(["xdotool", "type", "--delay", "15", text] if options.keys == "xdotool"
                            else ["wtype", "-s", "250", "-d", "15", text])


def point(x: int, y: int) -> None:
    if options.point == "sway":
        pointer.stdin.write(f"{x} {y}\n")
        pointer.stdin.flush()
    else:       # a warp makes no raw motion, so the last pixel is a real movement
        subprocess.run(["xdotool", "mousemove", str(x), str(y + 1), "mousemove_relative", "--", "0", "-1"], check=True)


class Until:
    """Yielded by the steps: wait for `ready` (or just for the time)."""

    def __init__(self, ready=lambda: False, seconds: float = 10.0):
        self.ready, self.end = ready, time.monotonic() + seconds


def picture(name: str):
    yield Until(lambda: not app.card.reveal.moving, 5)
    yield Until(seconds=0.4)
    if options.shot:
        path = (options.out / f"card-{options.rung}-{name}{options.suffix}.png").resolve()
        taken = subprocess.Popen([part.format(path) for part in shlex.split(options.shot)])
        yield Until(lambda: taken.poll() is not None, 10)
        check(f"a picture of {name}", path.is_file())


def read_aloud(where: str, *expected: str, ready: tuple = (), waiting: tuple = ()):
    """Every control on screen has a name a screen reader can say."""
    if options.aloud:
        check("a screen reader hears what the card announces", widgets.can_announce(app.card.window))
        app.card.hold("test")       # nobody touches it for longer than it would wait
        reader = subprocess.Popen([sys.executable, str(Path(__file__).with_name("read_aloud.py")), "com.harbor.assistant",
                                   "--expect", *expected, "--ready", *ready, "--waiting", *waiting])
        yield Until(lambda: reader.poll() is not None, 25)
        app.card.release("test")
        check(f"a screen reader can name every control: {where}", reader.poll() == 0)


def told() -> list[str]:
    """Everything a screen reader has been told to say so far."""
    return [json.loads(line) for line in heard.read_text(encoding="utf-8").splitlines()] if heard.is_file() else []


def by_keyboard():
    """Tab reaches every control once around, and shows where it is."""
    if not options.keys:
        return
    window, seen = app.card.window, []
    for _ in range(40):
        before = window.get_focus()
        key("Tab")
        yield Until(lambda: window.get_focus() is not before, 2)
        now = window.get_focus()
        if now in seen:
            break
        seen.append(now)
    print("  Tab went to", [f"{type(b).__name__} {b.get_tooltip_text() or ''}".strip() for b in seen], flush=True)
    names = {(b.get_tooltip_text() or "").split(" (")[0] for b in seen if b is not None}
    check("Tab reaches the header", {"New chat", "Close"} <= names, sorted(names))
    check("Tab goes around the card", len(seen) >= 6 and None not in seen, len(seen))


def send(text: str):
    """Types a question and presses Return; from inside when nothing here can press keys."""
    view = app.card.widget("ask")
    if options.keys:
        typing = type_in(text)
        yield Until(lambda: view.model.box == text and typing.poll() is not None, 10)
        check("what is typed lands in the box", view.model.box == text, repr(view.model.box))
        key("Return")
    if not options.keys or view.model.box != text:
        view.model.box = text
        view.model.submit()


def one_question():
    """The card's own question: nothing but a settled press on its yes is a yes."""
    card, heard = app.card, []

    def ask(title: str):
        card.ask(ConfirmCard(title, "It can't be undone.", allow="Delete", danger=True), heard.append)
        return button(card.window, "Delete")

    yes = ask("Delete this?")
    ask("And this?")
    yes.emit("clicked")
    check("a press before the question can be read does nothing", heard == [])
    check("and its button shows that it waits", yes.has_css_class("waiting"))
    yield from picture("question")
    yield Until(lambda: not yes.has_css_class("waiting"), 10)      # a notice that goes meanwhile starts the wait again
    check("its buttons look ready once they count", not yes.has_css_class("waiting"))
    yes.emit("clicked")
    yes.emit("clicked")
    check("a second press never answers the next question", heard == [Answer(True)], heard)
    key("Escape") if options.keys else card._answer(card._questions.first[0], Answer())
    yield Until(lambda: len(heard) == 2, 3)
    check("Escape is a no, and leaves the card open", heard[1:] == [Answer()] and card.state.open, heard)
    ask("One more?")
    card.close()
    check("closing the card is a no", heard[2:] == [Answer()], heard)
    ask("Asked of a closed card?")
    check("a question nobody can see is a no", heard[3:] == [Answer()], heard)


def places(*widgets_) -> list:
    boxes = [x.compute_bounds(app.card.window)[1] for x in widgets_]
    return [(round(b.get_x()), round(b.get_y()), round(b.get_width())) for b in boxes]


def day(_ctx):
    """Another page, as tall as the card is told it may be, with buttons down to its last line."""
    lines = widgets.vbox(*[widgets.button(f"Line {i}", style="chip") for i in range(80)], spacing=6)
    return widgets.vbox(widgets.heading("Your day"), widgets.scroll(lines, 4000), widgets.button("Plan my day"), spacing=8)


def elsewhere(view):
    """An approval that waits while another page is open, and one that comes back into sight."""
    card = app.card
    sentence = card._waiting.get("ask", "")
    check("the approval is announced to the card", sentence and not card.call.get_visible(), card._waiting)
    card.attention_over("ask")
    for page in ("tall", "day"):
        card.attention_over("ask")
        card.show_page(page)
        yield Until(lambda: not card.reveal.moving, 5)
        yield Until(seconds=0.6)
        still = [*card.tabs._buttons.values(), card.gear, card.pin,
                 *[x for x in walk(card.widget(page)) if isinstance(x, Gtk.Button)]]
        before = places(*still)
        card.attention("ask", sentence)
        yield Until(lambda: card.call.get_mapped() and not card.reveal.moving, 5)
        check(f"{page}: another page says that an approval waits", sentence in words(card.window) and "ask" in card.tabs._marks)
        yield from picture(f"waiting-{page}")
        check(f"{page}: and nothing on it moved", places(*still) == before, (before[-3:], places(*still)[-3:]))
        check(f"{page}: the whole card is still on the screen", *on_screen())
    button(card.window, "Open Ask").emit("clicked")
    button(view, "Allow once").emit("clicked") if button(view, "Allow once") else None
    yield Until(lambda: button(view, "Allow once"), 3)
    button(view, "Allow once").emit("clicked")
    check("it leads to the approval, and a double press allows nothing",
          card.state.page == "ask" and view.model.pending and not service.sent("/agent/approve"))
    check("the line and the mark go", not card.call.get_visible() and not card.tabs._marks)
    yield Until(lambda: view.model._settled(view.model.pending), 5)

    back = card.aside()
    yield Until(seconds=0.5)
    back()
    yield Until(lambda: button(view, "Allow once"), 5)
    button(view, "Allow once").emit("clicked")
    check("a press as the card comes back allows nothing", view.model.pending and not service.sent("/agent/approve"))
    card.notice("Something else to say.")
    button(view, "Allow once").emit("clicked")
    check("nor one as a notice moves the page", view.model.pending and not service.sent("/agent/approve"))
    yield Until(lambda: view.model._settled(view.model.pending), 5)
    check("then a press counts again", view.model._settled(view.model.pending))


def in_private():
    """A locked screen and a closed card: the answer arrives, and a screen reader is told nothing."""
    locked = [False]
    saver = Gio.DBusNodeInfo.new_for_xml(
        '<node><interface name="org.freedesktop.ScreenSaver"><method name="GetActive"><arg type="b" direction="out"/>'
        "</method></interface></node>").lookup_interface("org.freedesktop.ScreenSaver")
    app.bus.register_object("/ScreenSaver", saver, lambda *call: call[-1].return_value(GLib.Variant("(b)", (locked[0],))),
                            None, None)
    Gio.bus_own_name_on_connection(app.bus, "org.freedesktop.ScreenSaver", Gio.BusNameOwnerFlags.NONE, None, None)
    yield Until(lambda: _owned("org.freedesktop.ScreenSaver"), 5)
    model = app.card.widget("ask").model

    def ask():
        turns = len(model.turns)
        model.box = "What's on today?"
        model.submit()
        yield Until(lambda: len(model.turns) == turns + 2 and not model.busy)
        check("the answer came", len(model.turns) == turns + 2)
        yield Until(seconds=1.5)

    def card(shown: bool):
        if shown:
            app.card.open("key")
        else:
            app.card.close()
        yield Until(lambda: app.card.window.get_mapped() == shown and not app.card.reveal.moving, 5)

    before = len(told())
    yield from card(False)
    app.card.notice("Text to Priya: Sent")
    yield Until(seconds=1.5)
    check("a closed card reads out no notice", len(told()) == before, told()[before:])
    for name, lock, shown in (("behind a locked screen", True, True), ("from a closed card", False, False)):
        yield from card(shown)
        locked[0], before = lock, len(told())
        yield from ask()
        check(f"nothing is read out {name}", len(told()) == before, told()[before:])
    yield from card(True)
    before = len(told())
    yield from ask()
    check("with the card open and unlocked it is read again",
          len([x for x in told()[before:] if x.startswith("Harbor: ")]) == 1, told()[before:])
    yield from card(False)


def extensions(names: str) -> None:
    subprocess.run(["gsettings", "set", "org.gnome.shell", "enabled-extensions", names], check=True, timeout=10)


def through_a_lock(view):
    """GNOME stops its extensions as the screen locks and starts them again after, with the card open."""
    ready = lambda: view.model._settled(view.model.pending)     # noqa: E731
    yield Until(ready, 5)
    for what, names, present in (("goes", "[]", False), ("comes back", "['harbor@adjad.github.io']", True)):
        yield Until(seconds=1)
        check("the approval can be answered before", ready())
        extensions(names)
        yield Until(lambda: app.extension.present == present, 10)
        allow = button(view, "Allow once")
        check(f"the extension {what}, and the approval is still there", app.extension.present == present and allow)
        allow.emit("clicked")
        check("a press right after that allows nothing", view.model.pending and not service.sent("/agent/approve"))
        yield Until(ready, 10)
        check("a moment later a press counts again", ready())


class Standing:
    """GNOME's extension, as far as the icon and its menu see it."""

    def __init__(self):
        self.present, self.rows, self.told = True, [], lambda _ok: None

    def set_status(self, *_status):
        pass

    def set_menu(self, rows, done):
        self.rows, self.told = rows, done


def one_icon_and_its_menu():
    """The status icon makes way only for a button that has the menu, and only that menu's rows count."""
    real, chosen, other = app.extension, app._chosen, Standing()
    picked: list[str] = []
    app.extension, app._chosen = other, picked.append
    try:
        app._one_icon(False)
        app._refresh_menus()
        check("the icon stays until the button says that it has the menu", app.tray._shown and ("quit", "Quit Harbor") in other.rows)
        other.told(False)
        check("and stays beside an extension without a menu", app.tray._shown)
        other.told(True)
        check("then it makes way", not app.tray._shown)
        other.present = False
        other.told(True)
        check("a late word from an extension that is gone hides nothing", app.tray._shown)
        for row in ("", "nonsense", "restart", "setup"):     # not a row, or one that is not in the menu now
            app._extension_chosen(row)
        check("a row that is not in the menu does nothing", picked == [], picked)
        app._extension_chosen("quit")
        check("one that is does", picked == ["quit"], picked)
    finally:
        app.extension, app._chosen = real, chosen
        app._one_icon(False)
        app._refresh_menus()


def icon_comes_back():
    """GNOME's button stands in for the status icon only while it is there."""
    def rows() -> list[str]:
        return [row.id for row in app._menu() if not row.separator]

    for turn in ("first", "second"):
        yield Until(lambda: app.extension.present and not app.tray._shown, 10)
        check(f"with GNOME's button there is one icon ({turn} time)", app.extension.present and not app.tray._shown)
        extensions("[]")
        yield Until(lambda: not app.extension.present, 10)
        check(f"without the extension the status icon is back, with Quit ({turn} time)",
              not app.extension.present and app.tray._shown and "quit" in rows(), rows())
        yield Until(seconds=1)
        extensions("['harbor@adjad.github.io']")
    yield Until(lambda: app.extension.present and not app.tray._shown, 10)
    check("and steps aside again", not app.tray._shown)
    check("a closed card stays closed through all that", not app.card.state.open and not app.card.window.get_visible())


def after_a_reset():
    """Nothing a page held is shown, kept or saved again, and the new pages work."""
    card = app.card
    old = card.widget("ask")
    card.open("key")
    yield Until(lambda: card.window.get_mapped() and not card.reveal.moving, 5)
    check("there is a chat to forget", bool(old.model.turns) or bool(old.model.chats))
    old.model.box = "half a question"
    old.model.ctx.hold("test")
    old.model.ctx.on_hide(lambda: 1 / 0)        # a page's mistake as it goes
    shown, notify = [], app.notify
    app.notify = lambda notice, done=lambda ok: None: (shown.append(notice.key), done(True))
    reminder = {"type": "reminder", "event_id": "r-reset", "title": "Call the library", "commitment_id": "c",
                "stage": "soon", "when_label": "at 2 PM"}
    app._event(reminder)
    app._event(reminder)
    check("a reminder is shown once", len(shown) == 1, shown)
    card.notice("Text to Priya: Sent")
    app.service.events.emit({"type": "was_reset", "left": []})
    check("a notice from before is gone", "Priya" not in card.line.get_text(), card.line.get_text())
    app._event(reminder)
    app.notify = notify
    check("after a reset it is shown again, for the notification went too", len(shown) == 2, shown)
    first = "setup" if card.can("setup") else "ask"
    check("the card opens on its first page after a reset", card.state.page == first, card.state.page)
    card.show_page("ask")
    new = card.widget("ask")
    check("every page is made anew", new is not old and card.widget("tall") is None and card.widget("day") is None)
    check("the old page is gone from the card", old.get_parent() is None and not card.state.holding("ask:test"))
    check("the new one holds nothing", not new.model.turns and new.model.box == "", (new.model.turns, new.model.box))
    asked = len(service.calls)
    old.model.submit()
    yield Until(seconds=0.5)
    check("the old page can't ask any more", not [c for c in service.calls[asked:] if c[1] == "/agent"], service.calls[asked:])
    new.model.box = "What's on today?"
    new.model.submit()
    yield Until(lambda: len(new.model.turns) == 2 and not new.model.busy)
    today = time.localtime()
    check("the new page answers", len(new.model.turns) == 2, new.model.turns)
    check("the card says when", card.line.get_text() == f"Harbor was reset on {today.tm_mday} {time.strftime('%B', today)}.",
          card.line.get_text())
    card.close()
    yield Until(lambda: not card.window.get_visible(), 5)
    yield from what_a_reset_left()


def what_a_reset_left():
    """Nothing else says it, so it stays until the person closes it."""
    card, sentence = app.card, "Your passwords could not be deleted: the keyring is locked."
    closer = lambda: button(card.window, "Close this message")      # noqa: E731
    card.notice("Text to Priya: Sent")
    app.service.events.emit({"type": "was_reset", "left": [sentence]})
    yield Until(lambda: closer() and not card.reveal.moving, 5)
    check("what a reset could not delete is said, and when", f"Harbor was reset on {time.localtime().tm_mday} " in words(card.window)
          and f". {sentence}" in words(card.window), words(card.window))
    check("and nothing from before", not card.line.get_visible() and "Text to Priya" not in words(card.window),
          words(card.window))
    yield from picture("left-behind")
    check("the whole card is on the screen with it", *on_screen())
    card.notice("Something else.")
    card.show_page("day")
    yield Until(seconds=10)         # longer than any other notice
    card.open("key")
    yield Until(lambda: closer() and not card.reveal.moving, 5)
    check("the whole card is on the screen, also with a tall page", *on_screen())
    check("it outlasts other notices and pages", sentence in words(card.window) and "Something else" not in words(card.window))
    card.close()
    yield Until(lambda: not card.window.get_visible(), 5)
    card.open("key")
    yield Until(lambda: closer() and not card.reveal.moving, 5)
    check("and the card being closed", sentence in words(card.window))
    check("and Harbor being quit", sentence in (Settings().get("resetLeft") or ""))
    closer().grab_focus()
    closer().emit("clicked")
    yield Until(lambda: not card.reveal.moving, 5)
    check("the person closes it, and it is gone for good", sentence not in words(card.window) and not Settings().get("resetLeft"))
    check("the keyboard is still somewhere", card.window.get_focus() is not None and card.window.get_focus().get_mapped())
    app.service.events.emit({"type": "was_reset", "left": [sentence]})
    app.service.events.emit({"type": "was_reset", "left": None})
    check("a reset that begins takes it away", not card.kept.get_visible() and not Settings().get("resetLeft"))
    app.service.events.emit({"type": "was_reset", "left": [sentence]})
    app.service.events.emit({"type": "was_reset", "left": []})
    check("a later reset that deleted everything takes it away", not card.kept.get_visible() and not Settings().get("resetLeft"))
    card.show_page("ask")
    card.close()
    yield Until(lambda: not card.window.get_visible(), 5)


def steps():
    card, state = app.card, app.card.state
    yield Until(lambda: app.service.state()["state"] == "ready")
    if options.aloud:
        yield Until(lambda: "ready" in told(), 10)
        check("something listens as a screen reader does", "ready" in told())
    yield Until(lambda: card.placement.rung == options.rung, 5)      # the GNOME extension answers later
    check(f"the card uses {options.rung}", card.placement.rung == options.rung, card.placement.rung)
    check("the card opens when Harbor is started", state.open)
    if options.still:
        Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
        card.close()
        check("with animations off it closes at once", not card.reveal.moving)
        yield Until(lambda: not card.window.get_visible(), 3)
        card.open("key")
        yield Until(lambda: card.window.get_mapped(), 3)
        yield Until(seconds=0.05)
        check("and opens at once", not card.reveal.moving)
    yield from picture("home")
    yield Until(lambda: "What's due this week?" in words(card.window), 5)
    check("the chats and starters loaded", "What's due this week?" in words(card.window))
    width, height = card.window.get_width(), card.window.get_height()
    yield from read_aloud("home", "New chat (Ctrl+N)", "Close (Esc)", "Ask Harbor")
    yield from by_keyboard()
    card.widget("ask").composer.focus()
    check("the card is 640 wide", width == 640, (width, height))

    yield from send("What's on today?")
    view = card.widget("ask")
    yield Until(lambda: "Priya" in words(view.talk) and not view.model.busy)
    check("it answers", "2:00 PM:" in words(view.talk), words(view.talk))
    check("the bold and the list are drawn, not typed", "**" not in words(view.talk))
    yield from picture("answer")
    if options.aloud:
        yield Until(lambda: any(x.startswith("Harbor: ") for x in told()), 5)
        yield Until(seconds=0.3)
        answers = [x for x in told() if x.startswith("Harbor: ")]
        check("a screen reader says the answer once, without its marks", answers == [
            "Harbor: You have two things today:\n2:00 PM: Call the library about the late book\n"
            "5:30 PM: Pick up the boat from Priya"], told())
    check("the card grew for the answer", card.window.get_height() > height, card.window.get_height())

    yield from send("Move my boat notes to Archive")
    yield Until(lambda: view.model.pending is not None)
    if options.aloud:
        yield Until(lambda: any("needs your approval" in x for x in told()), 5)
        check("and says that it needs an approval, with the choices",
              [x for x in told() if "Choices: Deny, Always allow, Allow once." in x], told())
    check("it asks before it acts", button(view, "Allow once") and not service.sent("/agent/approve"))
    yield from picture("approval")
    check("the whole card is on the screen", *on_screen())
    yield from elsewhere(view)
    if options.rung == "gnome":
        yield from through_a_lock(view)
    yield Until(lambda: view.model._settled(view.model.pending), 5)
    yield Until(seconds=0.1)
    yield from read_aloud("a question", "Deny", "Always allow", "Allow once", ready=("Deny", "Always allow", "Allow once"))
    for yes in view.card_slot.get_first_child().yes:       # held there, for the reader is slower than 0.3 seconds
        widgets.set_waiting(yes, True)
    yield from read_aloud("a question that does not count yet", ready=("Deny",), waiting=("Always allow", "Allow once"))
    for yes in view.card_slot.get_first_child().yes:
        widgets.set_waiting(yes, False)
    button(view, "Allow once").emit("clicked")
    yield Until(lambda: not view.model.busy)
    approved = service.sent("/agent/approve")
    check("one yes was sent", len(approved) == 1 and approved[0]["approved"] is True, approved)
    yield Until(lambda: "I moved it to" in words(view.talk), 3)
    check("it says what it did", "I moved it to" in words(view.talk))
    yield from picture("done")

    service.publish({"type": "recording", "recording": {"kind": "ask", "since": 0, "system": False}})
    yield Until(lambda: card.recording.get_visible(), 3)
    check("a recording shows its sign", card.recording.get_visible() and app._status.recording)
    service.publish({"type": "recording", "recording": None})
    yield Until(lambda: not card.recording.get_visible(), 3)

    if options.keys:
        key("Escape")
    else:
        card.close()
    yield Until(lambda: not state.open and not card.window.get_visible(), 5)
    check("Escape closes it", not state.open and not card.window.get_visible())
    yield from picture("closed")

    check("harbor ctl reaches the running Harbor", _ctl("toggle"))
    yield Until(lambda: state.open, 5)
    check("harbor ctl opens it", state.open and card.window.get_visible())
    yield Until(lambda: not card.reveal.moving, 5)
    _ctl("toggle")
    yield Until(lambda: not card.window.get_visible() and not card.window.is_active(), 5)
    check("harbor ctl closes it", not card.window.get_visible())

    _launch()       # the dock or app grid icon, with Harbor already running
    yield Until(lambda: state.open, 5)
    check("launching Harbor again opens the running card", state.open and card.window.get_visible())
    yield Until(lambda: not card.reveal.moving, 5)
    card.close()
    yield Until(lambda: not card.window.get_visible() and not card.window.is_active(), 5)

    card.attention("ask", "Harbor needs your approval.")      # what Ask does for a question
    yield Until(seconds=0.6)
    check("a page that waits leaves the card closed", not state.open and not card.window.get_visible())
    check("and marks the icon", app._status.ready, app._status)
    card.attention_over("ask")
    check("the mark goes when it waits no longer", not app._status.ready, app._status)

    service.publish({"type": "reminder", "event_id": "e1", "title": "Call the library", "commitment_id": "c",
                     "stage": "soon", "when_label": "at 2 PM"})
    if app.notifier is not None and _owned("org.freedesktop.Notifications"):
        yield Until(lambda: service.sent("/assistant/events/e1/ack"), 5)
        check("a reminder is shown, and only then settled", service.sent("/assistant/events/e1/ack"))

    card.open("key")
    yield Until(lambda: not card.reveal.moving, 5)
    yield Until(lambda: card.window.is_active(), 2)     # where the desktop gives it the keyboard at all
    if card.auto_close:
        yield Until(seconds=6)
        check("opened on purpose, it waits to be read", card.window.get_visible(),
              {"active": card.window.is_active(), "wait": state.wait(), "inside": state.inside})
        state.pointer(True)
        state.pointer(False)
        card._watch()
        yield Until(lambda: not card.window.get_visible(), 8)
        check("it closes by itself when nobody is using it", not card.window.get_visible())

    card.open("key")
    yield Until(lambda: not card.reveal.moving, 5)
    tall = card.window.get_height()
    button(card.window, "New chat (Ctrl+N)").emit("clicked")
    yield Until(lambda: card.window.get_height() < tall, 3)
    check("the card shrinks when its page does", card.window.get_height() < tall, (tall, card.window.get_height()))
    yield from one_question()
    yield Until(lambda: not card.window.get_visible(), 5)
    if options.aloud:
        yield from in_private()
    if app.tray:
        one_icon_and_its_menu()
    if options.rung == "gnome":
        yield from icon_comes_back()
    yield from after_a_reset()

    if options.point:
        yield from push()
    card.open("key")
    yield Until(lambda: not card.reveal.moving, 5)
    card.ask(ConfirmCard("Still here?"), at_quit.append)


def push():
    """Harbor has no notch on Linux: resting the pointer at the top edge leaves the card closed."""
    card = app.card
    middle = Gtk.Widget.get_display(card.window).get_monitors().get_item(0).get_geometry().width // 2
    point(middle, 500)
    yield Until(seconds=0.3)
    point(middle, 0)
    yield Until(seconds=1.5)
    check("resting at the top edge does not open it", not card.state.open, strips())
    point(middle, 500)


def _owned(name: str) -> bool:
    return app.bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
                             GLib.Variant("(s)", (name,)), None, 0, 2000, None).unpack()[0]


def _ctl(command: str) -> bool:
    # In its own process, as a desktop's shortcut would run it. It must not be waited for here.
    code = f"import sys; sys.path.insert(0, {str(ROOT / 'linux')!r})\n" \
           f"from harbor_shell.card import ctl; sys.exit(ctl.send({command!r}, ['false']))"
    subprocess.Popen([sys.executable, "-c", code])
    return True


def _launch() -> None:
    """What a launcher does when Harbor runs already: the same application id, activated. In its own process."""
    code = ("import gi; gi.require_version('Gio', '2.0'); from gi.repository import Gio\n"
            f"a = Gio.Application(application_id={APP_ID!r}); a.register(None); a.activate()")
    subprocess.Popen([sys.executable, "-c", code])


def drive() -> bool:
    global waiting
    if waiting is not None and not waiting.ready() and time.monotonic() < waiting.end:
        return True
    try:
        waiting = next(script)
        return True
    except StopIteration:
        pass
    except Exception:  # noqa: BLE001 - reported, and the app still ends
        traceback.print_exc()
        failures.append("the steps ended early")
    app.quit()
    return False


at_quit: list = []
complaints: list = []
said = warnings.showwarning


def complained(message, category, *where):
    if "assertion" in str(message) or "CRITICAL" in str(message):
        complaints.append(str(message))
    said(message, category, *where)


warnings.showwarning = complained
warnings.simplefilter("always")
pointer = None
if options.point == "sway":
    pointer = subprocess.Popen([sys.executable, str(Path(__file__).with_name("wayland_pointer.py")), "1440", "900"],
                               stdin=subprocess.PIPE, text=True)
app = App(lambda say, agreed: service, found=[*discover()[0], PageSpec("tall", "Brief", 20, day, scrolls=False), PageSpec(
    "day", "Day", 30, lambda _ctx: widgets.vbox(widgets.label("Nothing else today."), widgets.button("Plan my day")))])
app.settings.set("setupFinished", True)
script, waiting = steps(), None
heard = Path(home) / "heard.jsonl"
ear = subprocess.Popen([sys.executable, str(Path(__file__).with_name("hear.py")), str(heard)]) if options.aloud else None


GLib.timeout_add(200, lambda: GLib.timeout_add(30, drive) and False)
GLib.timeout_add_seconds(150, lambda: (failures.append("out of time"), app.gtk.quit()) and False)
code = app.run()
if ear is not None:
    ear.terminate()
check("Harbor ends cleanly", code == 0, code)
check("GTK had nothing to complain about", not complaints, complaints)
check("quitting is a no", at_quit == [Answer()], at_quit)
if pointer:
    pointer.stdin.close()
assert ctl.APP_ID == app.gtk.get_application_id()
print("all passed" if not failures else f"{len(failures)} failed: {', '.join(failures)}", flush=True)
sys.exit(1 if failures else 0)
