"""`harbor window --self-test`: one question through the real card, for CI. Prints the answer."""
from __future__ import annotations

from typing import Any, Callable

from gi.repository import GLib

from ..client import EXIT_ANSWER, EXIT_CUT_OFF, EXIT_EMPTY, EXIT_ERROR, EXIT_START_FAILED
from .app import App


def verdict(turn: Any) -> int:
    if not turn.error:
        return EXIT_ANSWER
    if turn.text.endswith("The answer was cut off."):
        return EXIT_CUT_OFF
    return EXIT_EMPTY if turn.text == "The model returned an empty answer." else EXIT_ERROR


def run(start: Callable, question: str, timeout: float, out: Callable[[str], None] = print) -> int:
    app = App(start, alone=True)
    result = {"code": EXIT_START_FAILED}
    asked: list[Any] = []

    def finish(code: int, said: str) -> None:
        result["code"] = code
        out(said)
        app.gtk.quit()

    def changed(event: dict) -> None:
        if event["state"] == "ready" and not asked:
            app.card.open("key", "ask")
            view = app.card.widget("ask")
            asked.append(view.model)
            view.model.box = question
            view.model.submit()         # what Enter and the Send button do
            GLib.timeout_add(100, look)
        elif event["state"] == "down":
            tail = app.service.log_tail
            finish(EXIT_CUT_OFF if asked else EXIT_START_FAILED,
                   f"self-test failed: {event['detail']}" + (f"\n{tail}" if tail else ""))

    def look() -> bool:
        model = asked[0]
        turn = model.turns[-1] if model.turns else None
        if model.busy or (turn is not None and turn.role != "assistant"):
            return GLib.SOURCE_CONTINUE
        if turn is None:
            finish(EXIT_ERROR, "self-test failed: the question came back unanswered")
        elif verdict(turn) == EXIT_ANSWER:
            finish(EXIT_ANSWER, turn.text.strip())
        else:
            finish(verdict(turn), f"self-test failed: {turn.text} {turn.detail}".strip())
        return GLib.SOURCE_REMOVE

    app.service.events.on("service", changed)
    GLib.timeout_add(int(max(1, timeout) * 1000),
                     lambda: finish(EXIT_CUT_OFF, "self-test failed: no answer before the time limit") or False)
    app.run()
    return result["code"]
