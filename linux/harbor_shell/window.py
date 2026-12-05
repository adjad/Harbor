"""The Harbor window (GTK 4): a transcript, an entry, Send and a status line.

The window itself is thin. `Controller` decides what the window shows and when it
may send, and `Backend` owns the launcher and the service calls on one long-lived
thread (PR_SET_PDEATHSIG is tied to the thread that started the children, so that
thread must live as long as the window). Both are plain Python so they are tested
without GTK; `gi` is imported only inside run().
"""
from __future__ import annotations

import queue
import sys
import threading
from typing import Callable, Protocol

from .client import EXIT_ANSWER, EXIT_CUT_OFF, EXIT_START_FAILED, Client, TurnState

STARTING, READY, BUSY, FAILED = "starting", "ready", "busy", "failed"


class View(Protocol):
    def show(self, transcript: str, status: str, can_send: bool) -> None: ...
    def submit(self, text: str) -> None: ...          # put text in the entry and press Send
    def clear_entry(self) -> None: ...
    def finish(self, code: int) -> None: ...          # self-test only: quit with this code


def transcript_text(entries: list[tuple[str, str]], pending: str = "") -> str:
    blocks = [f"{who}:\n{text.strip()}" for who, text in entries]
    if pending:
        blocks.append(f"Harbor:\n{pending.strip()}")
    return "\n\n".join(blocks)


class Controller:
    """What the window shows, driven by the user and by the backend. Every method
    runs on the GTK main thread (the backend posts to it)."""

    def __init__(self, view: View, ask: Callable[[str], None], *, self_test: str | None = None,
                 out: Callable[[str], None] = print):
        self.view = view
        self.ask = ask
        self.self_test = self_test
        self.out = out
        self.state = STARTING
        self.entries: list[tuple[str, str]] = []
        self.pending = ""
        self.status = "Starting Harbor…"
        self.exit_code: int | None = None

    def render(self) -> None:
        self.view.show(transcript_text(self.entries, self.pending), self.status, self.state == READY)

    def _finish(self, code: int) -> None:
        if self.self_test is not None and self.exit_code is None:
            self.exit_code = code
            self.view.finish(code)

    # From the window.
    def send(self, text: str) -> bool:
        """The Send button and Enter in the entry both come here."""
        text = text.strip()
        if self.state != READY or not text:
            return False
        self.entries.append(("You", text))
        self.state, self.pending, self.status = BUSY, "", "Thinking…"
        self.view.clear_entry()
        self.render()
        self.ask(text)
        return True

    # From the backend thread, via the main loop.
    def progress(self, message: str) -> None:
        if self.state in (STARTING, BUSY):
            self.status = message
            self.render()

    def started(self) -> None:
        self.state, self.status = READY, "Ready."
        self.render()
        if self.self_test is not None:
            self.view.submit(self.self_test)

    def start_failed(self, message: str, log_tail: str) -> None:
        self.state = FAILED
        self.status = f"Harbor could not start: {message}"
        if log_tail:
            self.entries.append(("Log", log_tail))
        self.render()
        if self.self_test is not None:
            self.out(self.status + ("\n" + log_tail if log_tail else ""))
        self._finish(EXIT_START_FAILED)

    def turn_progress(self, answer: str, status: str) -> None:
        if self.state != BUSY:
            return
        self.pending = answer
        if status:
            self.status = status
        self.render()

    def _record(self, turn: TurnState) -> None:
        self.pending = ""
        if turn.error is not None:
            self.entries.append(("Harbor", f"Error: {turn.error}"))
            self.status = turn.error_detail or "The question failed."
        elif not turn.finished:
            self.entries.append(("Harbor", turn.answer or "(cut off)"))
            self.status = "The answer was cut off."
            # The client keeps the reason a connection dropped in the status.
            if turn.status.startswith("Connection to the service ended"):
                self.status += f" {turn.status}"
        elif not turn.answer.strip():
            self.entries.append(("Harbor", "(no answer)"))
            self.status = "The model returned an empty answer."
        else:
            self.entries.append(("Harbor", turn.answer))
            self.status = "Ready."

    def turn_done(self, turn: TurnState) -> None:
        code = turn.exit_code()
        self._record(turn)
        self.state = READY
        self.render()
        if self.self_test is not None:
            if code == EXIT_ANSWER:
                self.out(turn.answer.strip())
            else:
                self.out(f"self-test failed: {self.status}")
        self._finish(code)

    def stopped(self, turn: TurnState, message: str, log_tail: str) -> None:
        """The turn ended because a child exited: nothing more can be answered, so
        Send stays off. One call, so no Send can slip in between the turn and this."""
        self._record(turn)
        self.state = FAILED
        self.status = f"{message}. Close this window and start Harbor again."
        if log_tail:
            self.entries.append(("Log", log_tail))
        self.render()
        if self.self_test is not None and self.exit_code is None:
            self.out(f"self-test failed: {self.status}" + ("\n" + log_tail if log_tail else ""))
        # Never a pass: the turn did not finish normally.
        self._finish(turn.exit_code() or EXIT_CUT_OFF)

    def timed_out(self) -> None:
        if self.self_test is not None and self.exit_code is None:
            self.out("self-test failed: no answer before the time limit")
        self._finish(EXIT_CUT_OFF)


class Backend:
    """One thread for the window's lifetime: start the launcher, then answer questions
    one at a time. `post(fn, *args)` runs fn on the main thread."""

    def __init__(self, controller: Controller, start: Callable[[Callable[[str], None]], object],
                 post: Callable[..., None], *, client_factory=Client):
        self.controller = controller
        self._start = start
        self._post = post
        self._client_factory = client_factory
        self._questions: queue.Queue = queue.Queue()
        self._closing = threading.Event()
        self.launcher = None
        self.thread = threading.Thread(target=self._run, name="harbor-backend", daemon=True)

    def begin(self) -> None:
        self.thread.start()

    def ask(self, question: str) -> None:
        self._questions.put(question)

    def shutdown(self, timeout: float = 15) -> None:
        self._closing.set()
        self._questions.put(None)
        self.thread.join(1)
        if self.thread.is_alive() and self.launcher is not None:
            # A turn is still streaming: stopping the children ends its connection.
            self.launcher.stop()
        self.thread.join(timeout)

    def _run(self) -> None:
        from .launcher import LaunchError
        say = lambda message: self._post(self.controller.progress, message)  # noqa: E731
        try:
            self.launcher = self._start(say)
        except LaunchError as error:
            self._post(self.controller.start_failed, str(error), error.tail())
            return
        except Exception as error:  # noqa: BLE001 — shown in the window, not lost on a thread
            self._post(self.controller.start_failed, str(error), "")
            return
        try:
            if self._closing.is_set():
                return
            client = self._client_factory(self.launcher.service_port, self.launcher.app_key)
            self._post(self.controller.started)
            session = None
            while True:
                question = self._questions.get()
                if question is None or self._closing.is_set():
                    break

                def on_event(state: TurnState, change, _event) -> None:
                    if change in ("answer", "status"):
                        self._post(self.controller.turn_progress, state.answer, state.status)
                turn = client.ask(question, session_id=session, on_event=on_event,
                                  cancelled=self._closing.is_set)
                session = turn.session_id or session
                if (turn.error is not None or not turn.finished) and not self._closing.is_set():
                    # A child's connections close a moment before it can be seen to
                    # have exited. A dropped stream gets a second for that. An error the
                    # service sent proves the service was alive; only the engine may be
                    # on its way out, so a short look is enough and an ordinary error
                    # is not held up.
                    exited = self.launcher.exited(wait=1 if turn.error is None else 0.2)
                    if exited is not None:
                        # Leaving stops the other child too, so the model's memory is
                        # freed rather than held behind a window that cannot ask.
                        self._post(self.controller.stopped, turn, str(exited), exited.tail())
                        break
                self._post(self.controller.turn_done, turn)
        finally:
            self.launcher.stop()


def run(layout, *, self_test: str | None = None, timeout: float = 1800) -> int:
    import signal

    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gio, GLib, Gtk

    from .cli import _start

    # A self-test passes only when a turn completes; until then it counts as not started.
    result = {"code": EXIT_START_FAILED}

    def post(fn, *args) -> None:
        def call():
            fn(*args)
            return GLib.SOURCE_REMOVE
        GLib.idle_add(call)

    app = Gtk.Application(application_id="com.harbor.assistant.linux",
                          flags=Gio.ApplicationFlags.NON_UNIQUE)
    holder: dict = {}

    class GtkView:
        def __init__(self, window, buffer, scroller, entry, send, status):
            self.window, self.buffer, self.scroller = window, buffer, scroller
            self.entry, self.send_button, self.status = entry, send, status

        def show(self, transcript: str, status: str, can_send: bool) -> None:
            self.buffer.set_text(transcript, -1)
            self.status.set_text(status)
            self.send_button.set_sensitive(can_send)
            self.entry.set_sensitive(can_send)
            GLib.idle_add(self._scroll_to_end)

        def _scroll_to_end(self):
            adjustment = self.scroller.get_vadjustment()
            adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
            return GLib.SOURCE_REMOVE

        def submit(self, text: str) -> None:
            self.entry.set_text(text)
            on_send(None)

        def clear_entry(self) -> None:
            self.entry.set_text("")

        def finish(self, code: int) -> None:
            result["code"] = code
            app.quit()

    def on_send(_widget) -> None:
        controller = holder.get("controller")
        if controller is not None:
            controller.send(holder["view"].entry.get_text())

    def on_activate(application) -> None:
        if "controller" in holder:
            holder["view"].window.present()
            return
        window = Gtk.ApplicationWindow(application=application, title="Harbor")
        window.set_default_size(640, 520)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for side in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{side}")(12)
        buffer = Gtk.TextBuffer()
        transcript = Gtk.TextView(buffer=buffer)
        transcript.set_editable(False)
        transcript.set_cursor_visible(False)
        transcript.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_child(transcript)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        entry = Gtk.Entry()
        entry.set_hexpand(True)
        entry.set_placeholder_text("Ask Harbor…")
        entry.connect("activate", on_send)
        send = Gtk.Button(label="Send")
        send.connect("clicked", on_send)
        row.append(entry)
        row.append(send)
        status = Gtk.Label(xalign=0)
        status.set_wrap(True)
        box.append(scroller)
        box.append(row)
        box.append(status)
        window.set_child(box)

        view = GtkView(window, buffer, scroller, entry, send, status)
        controller = Controller(view, lambda q: holder["backend"].ask(q), self_test=self_test,
                                out=lambda text: print(text, flush=True))
        holder.update(view=view, controller=controller)
        holder["backend"] = Backend(controller, lambda say: _start(layout, say=say), post)
        controller.render()
        window.present()
        holder["backend"].begin()
        if self_test is not None:
            def expire():
                controller.timed_out()
                return GLib.SOURCE_REMOVE
            GLib.timeout_add_seconds(max(1, int(timeout)), expire)

    def on_shutdown(_application) -> None:
        backend = holder.get("backend")
        if backend is not None:
            backend.shutdown()

    def on_signal():
        app.quit()
        return GLib.SOURCE_REMOVE

    app.connect("activate", on_activate)
    app.connect("shutdown", on_shutdown)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, on_signal)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, on_signal)
    status = app.run([sys.argv[0]])
    return result["code"] if self_test is not None else status
