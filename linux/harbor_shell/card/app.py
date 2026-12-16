"""Harbor's shell as one running program: the card, its ways in, and the service behind it."""
from __future__ import annotations

import os
import signal
import sys
import time
import traceback
from collections import deque
from dataclasses import replace
from typing import Any, Callable

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from .. import pages  # noqa: E402
from ..kit import markdown, theme  # noqa: E402
from ..surface import layer, placement as places, portal_bus  # noqa: E402
from ..surface.gnome import GnomeExtension, refresh_seen  # noqa: E402
from ..surface.hotkeys import Hotkeys, own_connection  # noqa: E402
from . import notices  # noqa: E402
from ..kit import widgets  # noqa: E402
from .aloud import Aloud  # noqa: E402
from .backend import Service  # noqa: E402
from .card import Card  # noqa: E402
from .clipboard import READ, WRITE, Clipboard  # noqa: E402
from .notifications import KeyStore, Notifier  # noqa: E402
from .settings import Settings, state_dir  # noqa: E402
from .sign import Sign  # noqa: E402
from .shell import Shell  # noqa: E402
from .status import Status  # noqa: E402
from .tray import Tray, TrayItem  # noqa: E402

APP_ID = "com.harbor.assistant"
ACTIONS = ("ask", "voice", "look", "search", "toggle", "open")
NEEDS_LIBRARY = ("Harbor opens as a window. It can open at the top of the screen here once the "
                 "gtk4-layer-shell package is installed.")


def post(fn: Callable, *args: Any) -> None:
    """Runs on the main loop, from any thread."""
    def call() -> bool:
        fn(*args)
        return GLib.SOURCE_REMOVE
    GLib.idle_add(call)


class App:
    def __init__(self, start: Callable[[Callable[..., None], bool], Any], *, hidden: bool = False,
                 settings: Settings | None = None, found: list | None = None, alone: bool = False):
        self._hidden, self._found, self._alone = hidden, found, alone
        self.settings = settings or Settings()
        self.service = Service(start, post)
        # The window's identity on every desktop: what matches it to its menu entry and icon.
        GLib.set_prgname(APP_ID)
        GLib.set_application_name("Harbor")
        self.gtk = Gtk.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE if alone
                                   else Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.bus: Any = None
        self._keys_bus: Any = None
        self.card: Card | None = None
        self.hotkeys = Hotkeys()
        self.tray: Tray | None = None
        self.notifier: Notifier | None = None
        self.extension: GnomeExtension | None = None
        self._xd: Any = None
        self._tray_hosted = False
        # Where the recording sign can be seen, told to the service once the card's stream is open.
        self.sign = Sign(lambda path, body, done: self.service.api.post(path, body, done),
                         lambda on: self.card is not None and self.card.keep_open(on))
        self._counts: dict[str, int] = {}
        self._status = Status()
        self._handled: deque[str] = deque(maxlen=400)
        self._reset_trouble: list[str] = []
        self._started = False
        self.gtk.connect("startup", self._startup)
        self.gtk.connect("activate", self._activate)
        self.gtk.connect("shutdown", self._shutdown)
        for name in ACTIONS:
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _a, _p, what=name: self.act(what))
            self.gtk.add_action(action)
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda *_: self.quit())
        self.gtk.add_action(quit_action)

    def run(self) -> int:
        for sign in (signal.SIGINT, signal.SIGTERM):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sign, lambda: self.quit() or True)
        return self.gtk.run([sys.argv[0]])

    def quit(self) -> None:
        """The card first: a page may be waiting on a question, which is a no from here."""
        if self.card:
            self.card.close()
        self.gtk.quit()

    # ---- starting

    def _startup(self, _app: Any) -> None:
        display = Gdk.Display.get_default()
        if display is None:
            print("harbor: there is no display to draw on", file=sys.stderr)
            self.gtk.quit()
            return
        looks, self._keys_bus = portal_bus.connections(2) or (None, None)
        theme.install(display, bus=looks)
        self.bus = self.gtk.get_dbus_connection()
        shell = Shell(self)
        shell.apply_text_size()
        self.card = Card(self.gtk, self.service, shell, self.settings, self._pages(), badge=self._count)
        self.card.working = self._working
        self._watch_events()
        self._choose_place()
        self._listen_for_keys()
        if self.bus is not None:
            try:
                system = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
                system.set_exit_on_close(False)
            except GLib.Error:
                system = None
            aloud = Aloud(self.bus, system)
            widgets.unlocked, widgets.heard = aloud.unlocked, aloud.heard
            self.notifier = Notifier(self.bus, act=self._pressed, remember=KeyStore(state_dir() / "notified.json"))
            self.tray = Tray(self.bus, activate=lambda x, y: self._icon(), secondary=lambda: self.act("voice"),
                             items=self._menu, chosen=self._chosen, menu_opening=lambda: None, hosted=self._hosted)
            self.tray.set_reduced_motion(theme.current().reduced_motion)
            theme.on_change(lambda: self.tray and self.tray.set_reduced_motion(theme.current().reduced_motion))
        self._setup_shown()
        self.gtk.hold()         # Harbor runs on with its card closed
        self.service.begin()

    def _pages(self) -> list:
        if self._found is not None:
            return self._found
        found, problems = pages.discover()
        for name, why in problems.items():
            print(f"harbor: the page {name} could not be loaded: {why}", file=sys.stderr, flush=True)
        return found

    def _activate(self, _app: Any) -> None:
        """The launcher, or a second `harbor`: the running one opens."""
        first, self._started = not self._started, True
        if self.card is None or (first and self._hidden):
            return
        if first and self.card.shell.first_run and self.card.can("setup"):
            self.card.open("key", "setup")
        else:
            self.card.open("key")

    def _shutdown(self, _app: Any) -> None:
        if self.card:
            self.card.close()
        for part in (self.tray, self.notifier, self.extension, self.hotkeys):
            if part is not None:
                (getattr(part, "close", None) or part.stop)()
        if self._xd is not None:
            self._xd.close()
        self.service.close()

    # ---- where the card goes

    def _choose_place(self) -> None:
        lib = layer.library()
        if lib is not None:
            chosen: Any = layer.LayerPlacement(lib)
        elif places.is_x11_session() and (xd := self._x()) is not None:
            chosen = places.X11Placement(xd)
            self.card.reveal.square = not xd.has_compositor()
        else:
            chosen = self._window_place()
            if self.bus is not None and "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper():
                self.extension = GnomeExtension(self.bus, key=self._extension_key,
                                                button=self._extension_button, chosen=self._extension_chosen,
                                                changed=self._extension_changed)
                refresh_seen(self.bus)      # whether a log-out is still due after adding the extension
        self.card.place(chosen)
        self.card.closed = self._setup_shown
        self.card.waiting, self.card.waiting_over = self._page_waits, self._page_waits_no_more

    def _page_waits(self, page: str, sentence: str) -> None:
        """The card stays closed: the desktop's notification opens it on that page, and the icon is marked."""
        self._change_status(ready=True)
        if self.notifier:
            self.notifier.send(f"waiting:{page}", "Harbor", sentence, info={"page": page}, urgent=True)

    def _page_waits_no_more(self, page: str) -> None:
        if self.notifier:
            self.notifier.withdraw(f"waiting:{page}")
        if not self.card.waiting_pages:
            self._change_status(ready=False)

    def _setup_shown(self) -> None:
        """Setup left unfinished shows on the icon, with a way back to it in the menu."""
        unfinished = self.card.shell.first_run and self.card.can("setup")
        self._change_status(setup_needed=unfinished, setup_aside=unfinished)

    def _window_place(self) -> Any:
        wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
        gnome = "GNOME" in os.environ.get("XDG_CURRENT_DESKTOP", "").upper()
        return places.WindowPlacement(NEEDS_LIBRARY if wayland and not gnome and not layer.loaded() else "")

    def _x(self) -> Any:
        from ..surface.xlib import XDisplay, XUnavailable

        try:
            self._xd = XDisplay().open()
        except (XUnavailable, OSError):
            return None
        GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, self._xd.fd, GLib.IOCondition.IN,
                              lambda *_: self._xd.dispatch() or True)
        return self._xd

    # ---- the GNOME extension

    def _extension_changed(self, present: bool) -> None:
        was_open = self.card.state.open
        if was_open:
            self.card.placement.close()
        self.card.place(places.GnomePlacement(self.extension) if present else self._window_place())
        if was_open:
            self.card.placement.open(None, "exclusive")
            self.card.came_back()       # GNOME does this at every unlock, with whatever was waiting
        self._share_keys()
        self._one_icon(False)       # until the extension says that its button has the menu
        self._show_status()
        self.sign.set_tray(self._sign_hosted())

    def _one_icon(self, has_menu: bool) -> None:
        """GNOME's own button stands in for the status icon, but only while it can do what the icon can."""
        if self.tray:
            self.tray.set_shown(not (has_menu and self.extension.present))

    def _share_keys(self) -> None:
        """The extension takes the keys only where the desktop has no other way to give them."""
        wanted = bool(self.extension and self.extension.present and self.hotkeys.backend in ("manual", "extension"))
        if self.extension and self.extension.present:
            self.extension.grab_keys(wanted)
        if wanted != (self.hotkeys.backend == "extension"):
            self.hotkeys.set_from_extension(wanted)

    def _extension_key(self, name: str) -> None:
        self.act({"ask-voice": "voice"}.get(name, name))

    def _extension_button(self, which: int, monitor: int) -> None:
        if which == 2:
            self.act("voice")
        else:
            self.card.toggle("icon", monitor)

    def _extension_chosen(self, item: str) -> None:
        if any(row.id == item and row.enabled and not row.separator for row in self._menu()):
            self._chosen(item)

    # ---- keys, the icon and other programs

    def _listen_for_keys(self) -> None:
        chosen = self.settings.get("hotkeys")
        bus = self._keys_bus or (own_connection(self.bus) if self.bus is not None else None)
        self.hotkeys = Hotkeys(bus, self._xd,
                               chosen if isinstance(chosen, dict) else {}, self._save_key,
                               answered=self._keys_answered)
        self.hotkeys.fired = self._key
        self.hotkeys.changed = self._keys_changed
        self.hotkeys.start(self._may_ask_for_keys())

    def _keys_changed(self) -> None:
        self._share_keys()
        self.service.events.emit({"type": "hotkeys"})

    def _keys_answered(self, yes: bool) -> None:
        if yes or not self.settings.get("hotkeysAgreed"):       # an error later on does not undo a yes
            self.settings.set("hotkeysAgreed", yes)

    def _may_ask_for_keys(self) -> bool:
        """The desktop's own dialog comes up once: from setup when there is one, else at the first
        start with the card. After a yes every start asks, which shows nothing; after a no, none does."""
        agreed = self.settings.get("hotkeysAgreed")
        if isinstance(agreed, bool):
            return agreed
        return not self._hidden and not (self.card.shell.first_run and self.card.can("setup"))

    def _save_key(self, action: str, keys: str) -> None:
        saved = self.settings.get("hotkeys")
        self.settings.set("hotkeys", {**(saved if isinstance(saved, dict) else {}), action: keys})

    def _key(self, action: str, token: str) -> None:
        if token:
            self.card.window.set_startup_id(token)      # lets the desktop give the card the keyboard
        self.act(action)

    def act(self, what: str) -> None:
        """The same names from a shortcut, the icon's menu and `harbor ctl`."""
        card = self.card
        if card is None:
            return
        if what in ("ask", "toggle"):
            card.toggle("key")
        elif what == "open":
            card.open("key")
        elif what == "voice":
            card.open("key", "ask", {"voice": True})
        elif what == "look":
            card.open("key", "ask", {"look": True})
        elif what == "search":
            self._search()

    def _search(self) -> None:
        card = self.card
        if not card.can("search"):
            card.open("key")
        elif card.state.open and card.state.page == "search":
            card.close()
        else:
            from ..desktop.document import active_window

            target = active_window()        # before the card takes the keyboard from it
            card.open("key", "search", {"target": target})

    def _icon(self) -> None:
        self.card.toggle("icon")

    def _hosted(self, hosted: bool) -> None:
        self._tray_hosted = hosted
        self.sign.set_tray(self._sign_hosted())

    def _sign_hosted(self) -> bool:
        """The recording sign has an icon to show on: the tray icon has a host, or GNOME's own
        button, which shows the same state, stands in for it."""
        return self._tray_hosted or bool(self.extension and self.extension.present)

    def _card_shown(self, *_: Any) -> None:
        window = self.card.window
        self.sign.set_card(window.get_mapped() and window.get_visible())

    def _menu(self) -> list[TrayItem]:
        state = self.service.state()["state"]
        items = [TrayItem("ask", "Ask Harbor")]
        if self.card is not None and self.card.can("voice"):
            items.append(TrayItem("voice", "Ask by voice"))
        if self.card is not None and self.card.can("look"):
            items.append(TrayItem("look", "Look at the screen"))
        items.append(TrayItem("", "", separator=True))
        if self._status.setup_needed:
            items.append(TrayItem("setup", "Finish setting up Harbor"))
        if self.card is not None and self.card.can("settings"):
            items.append(TrayItem("settings", "Settings"))
        if state == "down":
            items.append(TrayItem("restart", "Start Harbor again"))
        return items + [TrayItem("", "", separator=True), TrayItem("quit", "Quit Harbor")]

    def _chosen(self, item: str) -> None:
        if item == "quit":
            self.quit()
        elif item == "restart":
            self.service.restart(lambda problem: self.card.notice(problem, bad=True) if problem else None)
        elif item in ("settings", "setup"):
            self.card.open("icon", item)
        else:
            self.act(item)

    # ---- the icon's state

    def _change_status(self, **changes: Any) -> None:
        status = replace(self._status, **changes)
        if status != self._status:
            self._status = status
            self._show_status()

    def _show_status(self) -> None:
        if self.tray:
            self.tray.set_status(self._status)
        self._refresh_menus()
        if self.extension:
            status = self._status
            self.extension.set_status(status.kind, status.due, -1 if status.download is None else status.download,
                                      status.label)

    def _refresh_menus(self) -> None:
        if self.tray:
            self.tray.refresh_menu()
        if self.extension:
            self.extension.set_menu([("", "") if row.separator else (row.id, row.title) for row in self._menu()],
                                    self._one_icon)

    def _count(self, page: str, count: int) -> None:
        self._counts[page] = max(0, count)
        self._change_status(due=self._counts.get("day", 0) + self._counts.get("brief", 0))

    def _working(self, working: bool) -> None:
        finished = self._status.working and not working
        self._change_status(working=working, ready=(finished and not self.card.state.open) or bool(self.card.waiting_pages))

    # ---- hub events

    def _watch_events(self) -> None:
        on = self.service.events.on
        on("*", self._event)
        on("service", self._service_changed)
        clipboard = Clipboard(self.card.window.is_active, markdown.copy_text, self._paste, self.card.ask,
                              lambda answer: self.service.api.post("/assistant/action_result", answer))
        on("ui_notify", self._asked_to_notify)
        on("ui_notify_close", lambda event: self.notifier and isinstance(event.get("key"), str)
           and self.notifier.withdraw(f"asked:{event['key']}"))
        self._clipboard = clipboard
        on(READ, clipboard.event)
        on(WRITE, clipboard.event)
        on("was_reset", self._was_reset)
        on("connected", lambda _event: self._learn_abilities())
        on("connected", lambda _event: self.sign.connected())
        on("hello", lambda _event: self.sign.hello())
        for change in ("map", "unmap", "notify::visible"):
            self.card.window.connect(change, self._card_shown)
        on("capabilities", lambda _event: self._learn_abilities())     # the tools on offer changed
        on("recording", lambda event: self._recording(isinstance(event.get("recording"), dict)))

    def _was_reset(self, event: dict) -> None:
        """A reset has begun (`left` is None), or the service has deleted what it kept. Either way the shell's
        own files and every page go; once it is over setup starts again and the card says what is left."""
        first = "setup" if self.card.can("setup") else "ask"
        if event.get("left") is None or not event.get("forgotten"):
            self._reset_trouble = self._forget_everything(first)
        if event.get("left") is None:
            return      # nothing is said until it is over
        left, self._reset_trouble = [*event["left"], *self._reset_trouble], []
        self.card.unsay()
        self.card.open("key", first)
        now = time.localtime()
        said = f"Harbor was reset on {now.tm_mday} {time.strftime('%B', now)}."
        self.card.keep(" ".join([said, *left]) if left else "")     # nothing else says what is left
        if not left:
            self.card.notice(said)

    def _forget_everything(self, first: str) -> list[str]:
        """Whatever fails, the rest still goes. Returns what could not be deleted."""
        trouble = []
        self._clipboard.forget()
        self._handled.clear()
        for clear in (self.settings.clear, *([self.notifier.forget] if self.notifier else [])):
            try:
                clear()
            except OSError:
                trouble.append("Harbor's window settings could not be deleted.")
        self.card.keep("")
        try:
            self.card.forget_pages(first)       # they still hold what was deleted, and could save it again
        except Exception:  # noqa: BLE001 - each page is thrown away on its own; this is only the rest
            traceback.print_exc(file=sys.stderr)
        return trouble

    @staticmethod
    def _paste(done: Callable[[Any], Any]) -> None:
        board = Gdk.Display.get_default().get_clipboard()

        def read(_board: Any, result: Any) -> None:
            try:
                done(board.read_text_finish(result))
            except GLib.Error:
                done(None)

        board.read_text_async(None, read)

    def _service_changed(self, event: dict) -> None:
        self._change_status(download=event.get("download"))
        if event["state"] != "ready":
            self.sign.down()
            self._recording(False)
        else:
            self.card.start_pages()
        self._refresh_menus()

    def _learn_abilities(self) -> None:
        """What this computer's service offers. Asked after each connection, since what was sent
        while there was none is not sent again, and a recording sign must never be missed."""
        def voice(status: int, answer: Any) -> None:
            self._ability("voice", status == 200)
            self._recording(status == 200 and isinstance(answer, dict) and isinstance(answer.get("recording"), dict))

        def computer(status: int, answer: Any) -> None:
            tools = answer.get("tools") if status == 200 and isinstance(answer, dict) else None
            screen = tools.get("screen_capture") if isinstance(tools, dict) else None
            self._ability("look", isinstance(screen, dict) and screen.get("available") is True)

        self.service.api.get("/voice/state", None, voice)
        self.service.api.get("/linux/capabilities", None, computer)

    def _ability(self, name: str, there: bool) -> None:
        if there != (name in self.card.abilities):
            (self.card.abilities.add if there else self.card.abilities.discard)(name)
            self.service.events.emit({"type": "abilities"})
            self._refresh_menus()

    def _recording(self, on: bool) -> None:
        self.card.set_recording(on)
        self.sign.set_recording(on)
        self._change_status(recording=on)

    def _event(self, event: dict) -> None:
        try:
            said = notices.for_event(event)
        except notices.Malformed:
            return
        if said is None:
            return
        identity = event.get("event_id") or ""
        if identity and identity in self._handled:
            self._acknowledge(event)
            return
        left = [len(said)]
        taken = [True]

        def done(ok: bool) -> None:
            left[0] -= 1
            taken[0] = taken[0] and ok
            if left[0] <= 0 and taken[0]:
                # Only what reached the person is settled. Otherwise the service offers it again.
                if identity:
                    self._handled.append(identity)
                self._acknowledge(event)

        if not said:
            done(True)
        for notice in said:
            self.notify(notice, done)

    def notify(self, notice: notices.Notice, done: Callable[[bool], Any] = lambda ok: None) -> None:
        if self.notifier is None:
            done(False)
            return
        if self.notifier.seen(notice.key):
            done(True)
            return
        self._send(notice, done)

    def _send(self, notice: notices.Notice, done: Callable[[bool], Any]) -> None:
        self.notifier.send(notice.key, notice.title, notice.body, actions=notice.actions, sound=notice.sound,
                           info={**notice.info, "page": notice.page, "args": notice.args}, urgent=notice.urgent, done=done)

    def _asked_to_notify(self, event: dict) -> None:
        """The service waits to hear whether the desktop took it. The same key replaces, every time."""
        action = event.get("action_id")

        def done(ok: bool) -> None:
            if isinstance(action, str) and action:
                self.service.api.post("/assistant/action_result", {
                    "action_id": action, "ok": ok, **({} if ok else {"error": "The desktop did not show it."})})

        try:
            notice = notices.asked(event)
        except notices.Malformed:
            notice = None
        if notice is None or self.notifier is None:
            done(False)
        else:
            self._send(notice, done)

    def _acknowledge(self, event: dict) -> None:
        call = notices.acknowledgement(event)
        if call:
            self.service.api.post(*call)

    def _pressed(self, _key: str, action: str, info: dict) -> None:
        request = notices.pressed(action, info)
        token = info.get("activation_token") or ""

        def go(status: int = 200, answer: Any = None) -> None:
            refused = notices.refusal(answer)
            if status == 200 and refused:
                self.notifier.send(f"refused:{info.get('notice')}", "Harbor", refused)
            elif status != 200:
                self.card.open("icon")
                self.card.notice("Harbor could not do that. Try again from here.", bad=True)
            elif request.page:
                if token:
                    self.card.window.set_startup_id(token)
                self.card.open("icon", request.page if self.card.can(request.page) else "ask", request.args)

        if request.path:
            self.service.api.post(request.path, request.body, go)
        else:
            go()


def run(start: Callable[[Callable[..., None], bool], Any], *, hidden: bool = False) -> int:
    return App(start, hidden=hidden).run()
