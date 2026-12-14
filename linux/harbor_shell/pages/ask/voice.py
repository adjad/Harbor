"""Asking by voice. The service owns the microphone; this follows what it hears."""
from __future__ import annotations

from typing import Any, Callable


class Voice:
    """`state`: "" (off), "loading", "listening" or "finishing". `unsealed`: while the microphone is
    open, the service's own sentence when what hears it runs without Harbor's sandbox, else ""."""

    def __init__(self, ctx: Any, changed: Callable[[], Any], said: Callable[[str], Any]):
        self.ctx, self._changed, self._said = ctx, changed, said
        self.state = self.heard = self.unsealed = ""
        self.level = 0.0
        self.speaking = False
        """An answer is being read aloud."""
        self._stream: Any = None
        self._run = 0

    @property
    def line(self) -> str:
        return {"loading": "Getting the microphone ready…", "listening": self.heard or "Listening…",
                "finishing": self.heard or "One moment…"}.get(self.state, "")

    def spoke(self, event: dict) -> None:
        """The hub's "speaking" event."""
        self.speaking = isinstance(event.get("speaking"), dict)
        self._changed()

    def toggle(self) -> None:
        if self.speaking and not self.state:
            self.ctx.api.post("/voice/speak/stop", {})
        elif not self.state:
            self.start()
        elif self.state == "listening":
            self.state = "finishing"
            self.ctx.api.post("/voice/listen/stop", {})
            self._changed()
        else:
            self.cancel()

    def start(self) -> None:
        if self.state:
            return
        self._run += 1
        run = self._run
        self.state, self.heard, self.unsealed, self.level = "loading", "", "", 0.0
        self._stream = self.ctx.api.stream("/voice/listen", {}, lambda event: self._event(run, event),
                                           lambda status, body: self._ended(run, status))
        # Asked each time the microphone opens: the sandbox may have been found missing since.
        self.ctx.api.get("/voice/state", None, lambda status, answer: self._sealed(run, status, answer))
        self._changed()

    def _sealed(self, run: int, status: int, answer: Any) -> None:
        unsealed = answer.get("unsealed") if status == 200 and isinstance(answer, dict) else None
        hearing = unsealed.get("hearing") if isinstance(unsealed, dict) else None
        if run != self._run or not isinstance(hearing, str) or not hearing.strip():
            return
        self.unsealed = hearing
        self._changed()

    def cancel(self) -> None:
        """Closes the microphone; nothing heard is kept."""
        if self._stream:
            self._stream.cancel()
        self._off()

    def _off(self) -> None:
        self._run += 1
        self._stream, self.state, self.heard, self.unsealed, self.level = None, "", "", "", 0.0
        self._changed()

    def _event(self, run: int, event: dict) -> None:
        if run != self._run:
            return
        kind = event.get("type")
        text = event.get("text") if isinstance(event.get("text"), str) else ""
        detail = event.get("detail") if isinstance(event.get("detail"), str) else ""
        if kind == "state" and event.get("state") in ("loading", "listening") and self.state != "finishing":
            self.state = event["state"]
        elif kind == "level" and isinstance(event.get("level"), (int, float)):
            self.level = min(max(float(event["level"]), 0.0), 1.0)
        elif kind == "partial":
            self.heard = text
        elif kind == "done":
            self._off()
            if text.strip():
                self._said(text.strip())
            return
        elif kind in ("nothing", "error"):
            self._off()
            self.ctx.notice(detail or "Harbor didn't hear anything.", bad=kind == "error")
            return
        self._changed()

    def _ended(self, run: int, status: int) -> None:
        if run == self._run:
            self._off()
            self.ctx.notice("Asking by voice isn't available here yet." if status == 404 else
                            "The microphone stopped. Nothing was kept.", bad=True)
