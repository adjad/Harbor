"""`harbor window`: what cli.py calls to open Harbor's card (`run`, at the end).

`Controller` and `Backend` belong to the first, plain window. Nothing but their own tests uses them
any more; they go when those tests do.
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


NO_CAIRO = ("Harbor cannot draw its window: pycairo is missing. Install it with "
            "`sudo apt install python3-gi-cairo` (Fedora: `sudo dnf install python3-cairo`).")


def prepare(layout) -> None:
    """Call before anything imports `gi`: see surface/layer.py."""
    from .surface import layer

    layer.preload(layout.backend_root.parent / "layer-shell" if layout.packaged else None)


def run(layout, *, self_test: str | None = None, timeout: float = 1800, hidden: bool = False) -> int:
    """Opens the card and stays until Harbor quits, or asks one question through it (`self_test`)."""
    prepare(layout)
    try:
        import cairo  # noqa: F401
    except ImportError:
        print(NO_CAIRO, file=sys.stderr, flush=True)
        return EXIT_START_FAILED
    from .cli import _start

    def start(say: Callable[[str], None]):
        return _start(layout, say=say)

    if self_test is not None:
        from .card import selftest

        return selftest.run(start, self_test, timeout, lambda text: print(text, flush=True))
    from .card import app

    return app.run(start, hidden=hidden)
