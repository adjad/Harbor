"""The card: its header and tabs, the page under them, and when it opens and closes."""
from __future__ import annotations

import sys
import time
import traceback
from dataclasses import replace
from typing import Any, Callable

from gi.repository import Gdk, GLib, Gtk

from ..kit import tokens, widgets as w
from ..kit.markdown_text import exact
from ..pages import SETTLE_SECONDS, Answer, ConfirmCard, PageSpec
from ..surface.placement import TITLE
from .context import Context
from .reveal import Reveal
from .state import CardState, Questions, strip

NOTICE_SECONDS = 6
KEPT = "resetLeft"
"""The setting that holds what a reset could not delete, until the person has closed that message."""
RECORDING_HOLD = "card:recording"      # something records and only the card can show it
BOTTOM_MARGIN = 12
CALL_ROOM = 44
"""Kept free under the tallest page for the line that leads to a waiting page, so it moves nothing."""
PAD = tokens.CARD_PADDING


class _Host:
    """One page: its context, and its widget once it has been opened."""

    def __init__(self, card: "Card", page: PageSpec):
        self.page = page
        self.ctx = Context(card, page)
        self.widget: Gtk.Widget | None = None
        self.started = False
        self.scroller: Gtk.ScrolledWindow | None = None

    def build(self) -> Gtk.Widget:
        if self.widget is None:
            try:
                page = self.page.build(self.ctx)
            except Exception:  # noqa: BLE001 - one broken page leaves the rest of Harbor working
                traceback.print_exc(file=sys.stderr)
                page = w.empty_state("This page could not open.", "The others still work.", icon_name="warning")
            if self.page.scrolls:
                page = self.scroller = w.scroll(page, 400)
            page.set_vexpand(True)
            self.widget = page
        return self.widget


class Card:
    def __init__(self, app: Any, service: Any, shell: Any, settings: Any, pages: list[PageSpec], *,
                 badge: Callable[[str, int], Any] = lambda page, count: None):
        self.app, self.service, self.shell, self.settings = app, service, shell, settings
        self.state = CardState(time.monotonic)
        self.state.pinned = bool(settings.get("pinned", False))
        self.wide = settings.get("twoColumns") is True
        self.placement: Any = None
        self.auto_close = True
        self.closed: Callable[[], Any] = lambda: None
        """Told when the card has gone."""
        self.waiting: Callable[[str, str], Any] = lambda page, sentence: None
        """Told when a page waits for the person while the card is closed: (page, its sentence)."""
        self.waiting_over: Callable[[str], Any] = lambda page: None
        self.working: Callable[[bool], Any] = lambda busy: None
        """Told when an answer starts and when it is over."""
        self._badge = badge
        self._hosts = {p.id: _Host(self, p) for p in pages}
        self._timer = self._notice_timer = self._fit_due = 0
        self._questions = Questions(time.monotonic, lambda: traceback.print_exc(file=sys.stderr))
        self._question: Gtk.Widget | None = None
        self._unseen: Callable[[], Any] = lambda: None
        self._waiting: dict[str, str] = {}
        self._aside = 0
        self._recording = False
        self._monitor: Any = None
        self._opened = 0
        self.abilities: set[str] = set()
        w.on_menu = self._menu
        self._build()
        w.readable = lambda: self.reveal.readable
        self._set_strip()

    # ---- building

    def _build(self) -> None:
        self.tabs = w.Segmented([("ask", "Ask")], "ask", lambda tab: self.show_page(tab, {}), name="Harbor's tabs")
        self.recording = w.hbox(w.icon("record", 10, "bad"), w.label("Recording", "footnote", tone="bad", wrap=False),
                                spacing=4)
        self.recording.set_visible(False)
        self.new_chat = w.icon_button("compose", "New chat (Ctrl+N)", self._new_chat)
        self.columns = w.icon_button("columns", "Two columns", self._toggle_wide)
        self.gear = w.icon_button("settings", "Settings (Ctrl+,)", self._toggle_settings)
        self.pin = w.icon_button("pin", "Keep open (Ctrl+P)", self.toggle_pin)
        close = w.icon_button("close", "Close (Esc)", self.close)
        header = w.hbox(w.Orb(26), w.label("Harbor", "headline", weight="medium", wrap=False), self.tabs, w.spacer(),
                        self.recording, self.new_chat, self.columns, self.gear, self.pin,
                        w.divider(vertical=True, margin=4), close, spacing=6)
        self.tabs.set_margin_start(8)
        self.line = w.label("", "body", tone="secondary")
        w.classes(self.line, "h-notice")
        self.kept_words = w.label("", "body", tone="bad", selectable=True)
        self.kept = w.hbox(w.icon("warning", 14, "bad"), w.scroll(self.kept_words, 120),
                           w.icon_button("close", "Close this message", self._seen_it))
        self.kept_words.set_hexpand(True)
        self.kept.set_visible(False)
        self.slot = w.vbox()
        self.stack = Gtk.Stack(vhomogeneous=False, hhomogeneous=False, vexpand=True,
                               transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=120)
        self.line.set_visible(False)
        self.slot.set_visible(False)
        self.call_words = w.label("", "body", weight="semibold", wrap=False, expand=True)
        self.call_button = w.button("Open", lambda: self._waiting and self.show_page(next(iter(self._waiting)), {}), "primary")
        self.call = w.hbox(w.icon("shield", 14, "warn"), self.call_words, self.call_button)
        self.call.set_visible(False)
        self.body = w.vbox(header, self.kept, self.line, self.slot, self.stack, self.call, spacing=10, css="harbor")
        w.margins(self.body, PAD - 4, PAD, PAD - 2, PAD)
        self.reveal = Reveal(self.body)
        self.reveal.resized = self._resized
        self.window = Gtk.ApplicationWindow(application=self.app, title=TITLE, decorated=False, resizable=False,
                                            child=self.reveal, css_classes=["h-card-window"], hide_on_close=True)
        self.window.connect("close-request", lambda *_: self.close() or True)
        self.window.connect("map", lambda *_: GLib.idle_add(self._mapped))
        self.window.connect("notify::is-active", self._active)
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.BUBBLE)
        keys.connect("key-pressed", self._key)
        self.window.add_controller(keys)
        seen = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        seen.connect("key-pressed", lambda *_: self._used())
        self.window.add_controller(seen)
        pointer = Gtk.EventControllerMotion(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        pointer.connect("enter", lambda *_: self._pointer(True))
        pointer.connect("leave", lambda *_: self._pointer(False))
        self.window.add_controller(pointer)
        press = Gtk.GestureClick(button=0, propagation_phase=Gtk.PropagationPhase.CAPTURE)
        press.connect("pressed", lambda *_: self._used())
        self.window.add_controller(press)
        self.keep(self.settings.get(KEPT))

    def place(self, placement: Any) -> None:
        """Before the window is first shown."""
        self.placement = placement
        self.auto_close = placement.rung != "window"
        placement.prepare(self.window)

    # ---- tabs

    def _set_strip(self) -> None:
        usable = [h.page for h in self._hosts.values() if h.page.tab and not h.page.unavailable()]
        self.shown = strip([(p.id, p.optional) for p in usable], self.settings.get("harbor.wildcardTabs"))
        self.tabs.set_options([(i, self._hosts[i].page.title) for i in self.shown], self.state.page)

    def setting_changed(self, key: str) -> None:
        if key == "harbor.wildcardTabs":
            self._set_strip()
        elif key == "twoColumns":
            self._set_wide(self.settings.get(key) is True)
        elif key == "textSize":
            self.shell.apply_text_size()
            self.fit_soon()

    def can(self, what: str) -> bool:
        host = self._hosts.get(what)
        return what in self.abilities if host is None else not host.page.unavailable()

    def start_pages(self) -> None:
        """Each page's `start`, once. The service has just answered for the first time."""
        for host in self._hosts.values():
            if host.page.start is None or host.started or host.page.unavailable():
                continue
            host.started = True
            try:
                host.page.start(host.ctx)
            except Exception:  # noqa: BLE001 - one broken page leaves the rest of Harbor working
                traceback.print_exc(file=sys.stderr)

    def forget_pages(self, then: str) -> None:
        """Throws away every page with all it holds, and shows `then` newly made. For after a reset."""
        self.unsay()
        self._questions.refuse_all()
        self._next_question()
        for page, host in self._hosts.items():
            try:
                host.ctx.end()
            except Exception:  # noqa: BLE001 - its connection has already gone; the others must go too
                traceback.print_exc(file=sys.stderr)
            if host.widget is not None and host.widget.get_parent() is not None:
                self.stack.remove(host.widget)
            for reason in self.state.holds(page):
                self.release(reason)
            self.badge(page, 0)
        self._waiting.clear()
        self._hosts = {page: _Host(self, host.page) for page, host in self._hosts.items()}
        self.wide, self.state.pinned = self.settings.get("twoColumns") is True, bool(self.settings.get("pinned", False))
        self.columns.set_active(self.wide)
        self.pin.set_icon("pin-on" if self.state.pinned else "pin")
        self.pin.set_active(self.state.pinned)
        self.shell.apply_text_size()
        self._set_strip()
        if self.service.state()["state"] == "ready":
            self.start_pages()
        self.show_page(then)
        self._watch()

    def badge(self, page: str, count: int) -> None:
        self.tabs.set_count(page, count)
        self._badge(page, count)

    def show_page(self, page: str, args: dict[str, Any] | None = None) -> None:
        host = self._hosts.get(page)
        if host is None:
            self.notice("That isn't part of this Harbor yet.")
            return
        why = host.page.unavailable()
        if why:
            self.notice(why)
            return
        before = self._hosts.get(self.state.page)
        if before is not None and before is not host:
            before.ctx.hidden()
        self.state.page = page
        widget = host.build()
        if widget.get_parent() is None:
            self.stack.add_named(widget, page)
        self.stack.set_visible_child(widget)
        if page in self.shown:
            self.tabs.select(page)
        else:
            self.tabs.select_none()
        self.gear.set_active(page == "settings")
        self.columns.set_visible(host.page.wide)
        self.new_chat.set_visible(page == "ask")
        self._show_waiting()
        if self.state.open and not self._aside:
            if args or not host.ctx.visible:
                host.ctx.shown(args or {})
            self.fit_soon()
        elif args:
            self.open("key", page, args)

    def _toggle_settings(self) -> None:
        self.show_page("ask" if self.state.page == "settings" else "settings", {})

    def _new_chat(self) -> None:
        self.show_page("ask", {"new": True})

    def _toggle_wide(self) -> None:
        self.settings.set("twoColumns", not self.wide)
        self._set_wide(not self.wide)

    def _set_wide(self, wide: bool) -> None:
        self.wide = wide
        self.columns.set_active(wide)
        for host in self._hosts.values():
            if host.page.wide and host.widget is not None:
                host.ctx.widened(wide)
        self.fit_soon()

    # ---- opening and closing

    def open(self, how: str, page: str | None = None, args: dict[str, Any] | None = None, monitor: Any = None) -> None:
        """`how`: "key" (the shortcut, a command, the launcher) or "icon" (the panel or tray icon, a
        notification). Only the person opens the card on Linux: nothing opens it by itself."""
        if self._aside:
            return
        if self.state.open:
            self._used()
            self.show_page(page or self.state.page, args or {})
            self.window.present()
            return
        page = page or "ask"
        self._monitor = monitor
        self.state.opened()
        self.columns.set_active(self.wide)
        self.pin.set_active(self.state.pinned)
        self.show_page(page, args or {})
        host = self._hosts[self.state.page]
        if not host.ctx.visible:
            host.ctx.shown(args or {})
        self._opened = 0
        size = self._size()
        self._opened = size[1]
        self.reveal.open(size)
        self.placement.open(monitor, self._keyboard())
        self._watch()

    def toggle(self, how: str, monitor: Any = None) -> None:
        self.close() if self.state.open else self.open(how, monitor=monitor)

    def close(self) -> None:
        if not self.state.open:
            return
        self.state.closed()         # first, so a question asked from here on is a no at once
        self._questions.refuse_all()
        self._next_question()
        self._watch()
        host = self._hosts.get(self.state.page)
        if host:
            host.ctx.hidden()

        def gone() -> None:
            if not self.state.open:
                self.placement.close()
                self.closed()
        self.reveal.close(gone)

    def attention(self, page: str, sentence: str) -> None:
        """A page waits for the person. A closed card stays closed: the desktop's notification and the
        icon say so, and the page's line is there when the person opens Harbor."""
        self._waiting[page] = sentence
        if self.state.open:
            self.say(sentence, urgent=True)
        else:
            self.waiting(page, sentence)
        self._show_waiting()

    @property
    def waiting_pages(self) -> tuple[str, ...]:
        return tuple(self._waiting)

    def attention_over(self, page: str) -> None:
        if self._waiting.pop(page, None) is not None:
            self.waiting_over(page)
            self._show_waiting()

    def _show_waiting(self) -> None:
        """Marks the tabs of pages that wait, and says so under any other page. Nothing else moves."""
        for page in self.shown:
            self.tabs.set_mark(page, page in self._waiting and page != self.state.page)
        page = next(iter(self._waiting), "")
        called = bool(page) and self.state.page not in self._waiting
        if called:
            self.call_words.set_text(self._waiting[page])
            w.set_title(self.call_button, f"Open {self._hosts[page].page.title}")
        if called != self.call.get_visible():
            self.call.set_visible(called)
            self.fit_soon()

    def came_back(self) -> None:
        """Something on the card has moved, or come back: no yes counts until it has been seen there."""
        self._time_question()
        self.service.events.emit({"type": "moved"})

    def _time_question(self) -> None:
        self._unseen()
        self._unseen = lambda: None
        self._questions.unseen()
        if self._questions.first and self._question:
            number = self._questions.first[0]
            self._unseen = w.when_settled(self._question, self._question.yes, SETTLE_SECONDS,
                                          lambda: self._questions.shown(number))

    def aside(self) -> Callable[[], None]:
        """Out of the way of another window, with everything as it was. Call the result to come back."""
        if self.placement.rung == "window" or not self.state.open:
            return self.came_back
        self._aside += 1
        self.hold("card:aside")
        self.placement.close()

        def back() -> None:
            self._aside -= 1
            self.release("card:aside")
            if not self._aside and self.state.open:
                self.state.used()
                self.placement.open(self._monitor, self._keyboard())
                self.came_back()
        return back

    def step_back(self) -> None:
        """Something was opened in another app: this would only cover it."""
        if self.auto_close and not self.state.pinned and not self.state.holding(RECORDING_HOLD):
            GLib.timeout_add(150, lambda: self.close() and False)

    def dialog_parent(self) -> Gtk.Window | None:
        return self.window if self.placement.rung == "window" else None

    def launch_context(self) -> Any:
        return self.window.get_display().get_app_launch_context()

    # ---- staying open, and the keyboard

    def hold(self, reason: str) -> None:
        if reason == "ask:answer" and not self.state.holding(reason):
            self.working(True)
        self.state.hold(reason)
        self._watch()

    def release(self, reason: str) -> None:
        if not self.state.holding(reason):
            return
        self.state.release(reason)
        if reason == "ask:answer":
            self.working(False)
        self._watch()

    def widget(self, page: str) -> Gtk.Widget | None:
        return self._hosts[page].widget if page in self._hosts else None

    def toggle_pin(self) -> None:
        self.state.pinned = not self.state.pinned
        self.settings.set("pinned", self.state.pinned)
        self.pin.set_icon("pin-on" if self.state.pinned else "pin")
        self.pin.set_active(self.state.pinned)
        self.state.used()
        self._watch()

    def _menu(self, popover: Gtk.Popover) -> None:
        self.hold("card:menu")
        popover.connect("closed", lambda *_: self.release("card:menu"))

    def _pointer(self, inside: bool) -> None:
        self.state.pointer(inside)
        self._watch()

    def _active(self, window: Gtk.Window, _what: Any) -> None:
        active = window.is_active()
        self.state.focus(active)
        if not active:
            self._watch()

    def _used(self) -> bool:
        self.state.used()
        self._watch()
        return False

    _given = ""

    def _keyboard(self) -> str:
        self._given = self.state.keyboard
        return self._given

    def _watch(self) -> None:
        """After anything that decides how long the card stays or who has the keyboard."""
        if self.state.open and not self._aside and self.state.keyboard != self._given:
            self.placement.keyboard(self._keyboard())
        wait = self.state.wait() if self.auto_close else None
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0
        if wait is not None:
            self._timer = GLib.timeout_add(int(wait * 1000) + 20, self._waited)

    def _waited(self) -> bool:
        self._timer = 0
        if self.state.wait() == 0:
            self.close()
        else:
            self._watch()
        return GLib.SOURCE_REMOVE

    def _key(self, _controller, key, _code, state) -> bool:
        mods = state & Gtk.accelerator_get_default_mod_mask()
        if key == Gdk.KEY_Escape and not mods:
            if self._questions.first:
                self._answer(self._questions.first[0], Answer())
            else:
                self.close()
            return True
        if mods != Gdk.ModifierType.CONTROL_MASK:
            return False
        if Gdk.KEY_1 <= key <= Gdk.KEY_9:
            at = key - Gdk.KEY_1
            if at < len(self.shown):
                self.show_page(self.shown[at], {})
            return True
        action = {Gdk.KEY_n: self._new_chat, Gdk.KEY_p: self.toggle_pin, Gdk.KEY_comma: self._toggle_settings,
                  Gdk.KEY_q: lambda: self.app.activate_action("quit", None)}.get(key)
        if action:
            action()
        return action is not None

    # ---- size

    def _room(self) -> tuple[int, int]:
        """The largest card this screen has room for."""
        monitors = Gdk.Display.get_default().get_monitors()
        monitor = self._monitor if isinstance(self._monitor, Gdk.Monitor) else None
        if monitor is None and isinstance(self._monitor, int) and 0 <= self._monitor < monitors.get_n_items():
            monitor = monitors.get_item(self._monitor)
        surface = self.window.get_surface()
        if monitor is None and surface is not None and self.window.get_mapped():
            monitor = Gdk.Display.get_default().get_monitor_at_surface(surface)
        box = (monitor or monitors.get_item(0)).get_geometry()
        # 48: a desktop's bar, and the gap under it.
        room = box.height - 48
        tallest = getattr(self.placement, "tallest", None)
        if tallest is not None and self._opened:
            room = min(room, tallest(box.height, self._opened))
        return box.width - 2 * BOTTOM_MARGIN, room - BOTTOM_MARGIN

    def _size(self) -> tuple[int, int]:
        host = self._hosts[self.state.page]
        room_w, room_h = self._room()
        width = min(tokens.CARD_WIDTH_WIDE if self.wide and host.page.wide else tokens.CARD_WIDTH, room_w)
        limit = min(room_h - CALL_ROOM, int((room_h + 48) * host.page.max_height))
        if host.scroller is not None:
            host.scroller.set_max_content_height(max(limit - 70, 120))
        if self.call.get_visible():
            limit += self.call.measure(Gtk.Orientation.VERTICAL, -1)[1] + self.body.get_spacing()
        least, natural, _, _ = self.body.measure(Gtk.Orientation.VERTICAL, width)
        return width, max(min(natural, limit), least)

    def fit_soon(self) -> None:
        if not self._fit_due:
            # Before the next frame is drawn, and once however many times it is asked for.
            self._fit_due = GLib.idle_add(self._fit, priority=GLib.PRIORITY_HIGH_IDLE + 5)

    def _fit(self) -> bool:
        self._fit_due = 0
        if self.state.open and not self._aside:
            self.reveal.fit(self._size())
        return GLib.SOURCE_REMOVE

    def _resized(self, width: int, height: int) -> None:
        if self.window.get_mapped():
            self.placement.resized(width, height)

    def _mapped(self) -> bool:
        self.placement.resized(*self.reveal.window)
        self.reveal._region()
        return GLib.SOURCE_REMOVE

    # ---- what the card says and asks

    def say(self, sentence: str, *, urgent: bool = False) -> None:
        w.announce(self.window, sentence, urgent=urgent, still=lambda: self.state.open)

    def notice(self, text: str, *, bad: bool = False) -> None:
        self.line.set_text(text)
        w.toggle_class(self.line, "bad", bad)
        if not self.line.get_visible():
            self.line.set_visible(True)
            self.came_back()
        self.say(text)
        if self._notice_timer:
            GLib.source_remove(self._notice_timer)

        def over() -> bool:
            self._notice_timer = 0
            self.line.set_visible(False)
            self.came_back()
            self.fit_soon()
            return GLib.SOURCE_REMOVE

        self._notice_timer = GLib.timeout_add_seconds(NOTICE_SECONDS + len(text) // 40, over)
        self.fit_soon()

    def keep(self, text: Any) -> None:
        """Says `text` until the person closes it, also after Harbor has been started again."""
        text = text if isinstance(text, str) else ""
        if text != self.settings.get(KEPT, ""):
            self.settings.set(KEPT, text or None)
        self.kept_words.set_text(text)
        if bool(text) != self.kept.get_visible():
            self.kept.set_visible(bool(text))
            self.came_back()
        if text:
            self.say(text)
        self.fit_soon()

    def _seen_it(self) -> None:
        self.window.child_focus(Gtk.DirectionType.TAB_FORWARD)      # or the keyboard would be nowhere
        self.keep("")

    def unsay(self) -> None:
        if self._notice_timer:
            GLib.source_remove(self._notice_timer)
            self._notice_timer = 0
        self.line.set_text("")
        if self.line.get_visible():
            self.line.set_visible(False)
            self.came_back()

    def set_recording(self, on: bool) -> None:
        self.recording.set_visible(on)

    def keep_open(self, on: bool) -> None:
        """While something records and no icon can show its sign, the card is the sign: nothing
        closes it by itself. The person still can, and the service then hears so."""
        (self.hold if on else self.release)(RECORDING_HOLD)

    def ask(self, card: ConfirmCard, done: Callable[[Answer], Any]) -> None:
        """One question at a time. No answer is a no."""
        if not self.state.open:
            done(Answer())
            return
        alone = self._questions.first is None
        self._questions.add(card, done)
        if alone:
            self._next_question()

    def _next_question(self) -> None:
        """Draws the first question waiting, or puts the page back when there is none."""
        while (first := self._questions.first) is not None:
            try:
                self._show_question(*first)
                self.came_back()
                return
            except Exception:  # noqa: BLE001 - what cannot be shown cannot be agreed to
                traceback.print_exc(file=sys.stderr)
                self._questions.answer(first[0], Answer())
        w.clear(self.slot)
        self._question = None
        self.slot.set_visible(False)
        self.stack.set_sensitive(True)
        self.release("card:question")
        self.came_back()
        self.fit_soon()

    def _answer(self, number: int, answer: Answer) -> None:
        if self._questions.answer(number, answer):
            self._next_question()

    def _show_question(self, number: int, card: ConfirmCard) -> None:
        w.clear(self.slot)
        card = replace(card, **{name: exact(getattr(card, name)) for name in ("title", "detail", "preview", "always")
                                if getattr(card, name)})
        deny = w.button(card.deny, lambda: self._answer(number, Answer()))
        always = w.button("Always allow", lambda: self._answer(number, Answer(True, True))) if card.always else None
        allow = w.button(card.allow, lambda: self._answer(number, Answer(True)), "danger" if card.danger else "primary")
        preview = None
        if card.preview:
            words = w.label(card.preview, "footnote", tone="secondary", mono=True, selectable=True)
            preview = w.vbox(w.scroll(words, 220), css="h-code")
        question = w.card(
            w.hbox(w.icon("warning" if card.danger else "shield", 14, "bad" if card.danger else "warn"),
                   w.heading(card.title, "callout")),
            w.label(card.detail, "body", tone="secondary") if card.detail else None, preview,
            w.label(card.always, "footnote", tone="muted") if card.always else None,
            w.hbox(w.spacer(), deny, always, allow), style="ready")
        self.slot.append(question)
        question.yes = [b for b in (always, allow) if b]
        self._question = question
        self.slot.set_visible(True)
        self.stack.set_sensitive(False)
        self.hold("card:question")
        self.say(f"{card.title} {card.detail}".strip(), urgent=True)
        deny.grab_focus()       # Return on a card that has just appeared must never mean yes
        self.fit_soon()
