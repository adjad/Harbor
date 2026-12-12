"""The clipboard, on desktops that let only the window in front use it (GNOME on Wayland).

The service asks with a hub event and waits; the answer goes to /assistant/action_result. Copying
was already allowed when the tool ran. Reading asks the person here, every time, and what was
read goes to the service alone."""
from __future__ import annotations

from typing import Any, Callable

from ..pages import Answer, ConfirmCard

READ, WRITE = "ui_clipboard_read", "ui_clipboard_write"
LIMIT = 200_000
QUESTION = ConfirmCard("Let Harbor read the clipboard?", "It reads the text that is there now, this once.",
                       allow="Share once")


class Clipboard:
    """`focused()` says whether the card is the window in front; `copy(text)` and `paste(done)` are the
    display's clipboard, where `done` gets the text or None when it holds no text."""

    def __init__(self, focused: Callable[[], bool], copy: Callable[[str], Any],
                 paste: Callable[[Callable[[str | None], Any]], Any],
                 ask: Callable[[ConfirmCard, Callable[[Answer], Any]], Any], report: Callable[[dict], Any]):
        self._focused, self._copy, self._paste, self._ask, self._report = focused, copy, paste, ask, report
        self._reading = False
        self._round = 0

    def forget(self) -> None:
        """After a reset: what is being read now is not handed on."""
        self._round += 1
        self._reading = False

    def event(self, event: dict) -> None:
        action = event.get("action_id")
        if not isinstance(action, str) or not action:
            return

        def answer(ok: bool, reason: str = "", **more: Any) -> None:
            self._report({"action_id": action, "ok": ok, **({} if ok else {"reason": reason, "error": reason}), **more})

        if not self._focused():
            answer(False, "not_focused")
        elif event.get("type") == WRITE:
            text = event.get("text")
            if not isinstance(text, str) or not text:
                answer(False, "not_text")
                return
            self._copy(text)
            answer(True)
        elif event.get("type") == READ:
            self._read(answer)

    def _read(self, answer: Callable) -> None:
        if self._reading:
            answer(False, "busy")
            return
        self._reading, now = True, self._round

        def decided(said: Answer) -> None:
            if not said:
                self._reading = False
                answer(False, "declined")
            else:
                self._paste(pasted)

        def pasted(text: str | None) -> None:
            if now != self._round:
                return
            self._reading = False
            if text is None:
                answer(False, "not_text")
            else:
                answer(True, text=text[:LIMIT])

        self._ask(QUESTION, decided)
