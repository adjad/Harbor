"""What pages may ask about the shell itself (the Shell of Interface 3)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

from gi.repository import GLib

from ..kit import theme
from ..surface import gnome
from . import autostart

LOOK_WAIT_MS = 220
"""Long enough for the desktop to draw a frame without the card."""


def extension_source() -> Path | None:
    """The extension that came with this Harbor: beside the shell in the package, or in a checkout."""
    here = Path(__file__).resolve().parents[2]
    for folder in (here / "gnome-extension" / gnome.UUID, here.parent / "gnome-extension" / gnome.UUID):
        if (folder / "metadata.json").is_file():
            return folder
    return None


class Shell:
    def __init__(self, app: Any):
        self._app = app

    @property
    def first_run(self) -> bool:
        return not self._app.settings.get("setupFinished", False)

    def service(self) -> dict:
        return self._app.service.state()

    def surface(self) -> dict:
        placement = self._app.card.placement
        return {"rung": placement.rung, "sentence": placement.sentence}

    def hotkeys(self) -> list[dict]:
        return self._app.hotkeys.rows()

    def set_hotkey(self, action: str, done: Callable[[dict], Any]) -> None:
        self._app.hotkeys.change(action, self._app.card.window, done)

    def extension(self) -> dict:
        dirs = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
        return gnome.extension_state(os.environ.get("HOME") or Path.home(), dirs.split(":"))

    def install_extension(self, done: Callable[[str], Any]) -> None:
        source = extension_source()
        if source is None:
            done("This copy of Harbor came without its GNOME extension.")
            return
        gnome.install(source, done, connection=self._app.bus)

    def remove_extension(self) -> str:
        return gnome.remove()

    def autostart(self) -> bool:
        return autostart.enabled()

    def set_autostart(self, on: bool) -> str:
        return autostart.set_enabled(on)

    def restart_service(self, done: Callable[[str], Any], download: bool = False, vault: str | None = None,
                        question: dict | None = None, unlock: tuple | None = None) -> None:
        self._app.service.restart(done, download=download, vault=vault, question=question, unlock=unlock)

    def apply_text_size(self) -> None:
        size = self._app.settings.get("textSize", 1.0)
        theme.theme().set(text_size=size if isinstance(size, (int, float)) and not isinstance(size, bool) else 1.0)

    def look(self, region: str, done: Callable[[dict], Any]) -> None:
        """The card steps aside first, so it is never in its own picture."""
        api, back = self._app.service.api, self._app.card.aside()

        def finish(result: dict) -> None:
            back()
            done(result)

        def taken(status: int, answer: Any) -> None:
            if status != 200 or not isinstance(answer, dict) or not answer.get("ok"):
                reason = answer.get("reason") if isinstance(answer, dict) else None
                finish({"ok": False, "reason": reason if isinstance(reason, str) and reason
                        else "Harbor could not take a picture of the screen."})
                return
            path = f"/desktop/look/{answer.get('image_id')}"

            def read(code: int, data: bytes) -> None:
                api.delete(path, {})    # one read, then the service forgets it
                if code != 200 or not data:
                    finish({"ok": False, "reason": "Harbor could not read the picture it took."})
                    return
                finish({"ok": True, "image": data, "label": answer.get("label") or "Screen",
                        "warning": answer.get("warning") or "", "must_confirm": answer.get("must_confirm") is True})

            api.data(path, read)

        GLib.timeout_add(LOOK_WAIT_MS, lambda: api.post("/desktop/look", {"region": region}, taken) and False)
