"""`harbor window --self-test`: one question through the real card, for CI. Prints the answer."""
from __future__ import annotations

from typing import Any, Callable

from ..client import EXIT_ANSWER, EXIT_CUT_OFF, EXIT_EMPTY, EXIT_ERROR, EXIT_START_FAILED

# The same line as `harbor ask`'s: a command never answers for the person.
VAULT_WAITS = "A change to the vault is waiting for your answer. Open Harbor's window to answer it."
VAULT_LOCKED = "Harbor's vault is locked. Open Harbor's window to unlock it."


def verdict(turn: Any) -> int:
    if not turn.error:
        return EXIT_ANSWER
    if turn.text.endswith("The answer was cut off."):
        return EXIT_CUT_OFF
    return EXIT_EMPTY if turn.text == "The model returned an empty answer." else EXIT_ERROR


class SelfTest:
    """What the test makes of what happens. No GTK here. `ask()` sends the question as a person
    would and returns Ask's model; `end(code, words)` is called once."""

    def __init__(self, ask: Callable[[], Any], end: Callable[[int, str], Any]):
        self._ask, self._end, self._over = ask, end, False
        self.model: Any = None

    def _finish(self, code: int, words: str) -> None:
        if not self._over:
            self._over = True
            self._end(code, words)

    def service(self, event: dict, log_tail: str = "") -> None:
        if event["state"] == "ready" and self.model is None:
            self.model = self._ask()
        elif event["state"] == "down" and event.get("vault_question"):
            self._finish(EXIT_START_FAILED, VAULT_WAITS)
        elif event["state"] == "down" and (event.get("vault_locked") or {}).get("needs") in ("passphrase", "recovery"):
            self._finish(EXIT_START_FAILED, VAULT_LOCKED)
        elif event["state"] == "down":
            self._finish(EXIT_CUT_OFF if self.model else EXIT_START_FAILED,
                         f"self-test failed: {event['detail']}" + (f"\n{log_tail}" if log_tail else ""))

    def look(self) -> bool:
        """Every moment. False once there is nothing more to look for."""
        if self._over:
            return False
        if self.model is None or self.model.busy:
            return True
        turn = self.model.turns[-1] if self.model.turns else None
        if turn is None or turn.role != "assistant":
            self._finish(EXIT_ERROR, "self-test failed: the question came back unanswered")
        elif verdict(turn) == EXIT_ANSWER:
            self._finish(EXIT_ANSWER, turn.text.strip())
        else:
            self._finish(verdict(turn), f"self-test failed: {turn.text} {turn.detail}".strip())
        return False

    def late(self) -> bool:
        self._finish(EXIT_CUT_OFF, "self-test failed: no answer before the time limit")
        return False


def run(start: Callable, question: str, timeout: float, out: Callable[[str], None] = print) -> int:
    from gi.repository import GLib

    from .app import App

    app, codes = App(start, alone=True), []

    def ask() -> Any:
        app.card.open("key", "ask")
        model = app.card.widget("ask").model
        model.box = question
        model.submit()         # what Return and the Send button do
        return model

    def end(code: int, words: str) -> None:
        codes.append(code)
        out(words)
        app.quit()

    test = SelfTest(ask, end)
    # A moment later, so the Ask page has heard of it first and sends the question at once.
    app.service.events.on("service", lambda event: GLib.idle_add(
        lambda: test.service(event, app.service.log_tail) and False))
    GLib.timeout_add(100, test.look)
    GLib.timeout_add(int(max(1, timeout) * 1000), test.late)
    app.run()
    return codes[0] if codes else EXIT_START_FAILED
