"""Optional downloads: voice typing, voices, reading text in pictures, the NVIDIA engine pack.

The service lists what this computer can use (service/setup/extras.py). Each says what it is for
and how big it is before anything is downloaded, and nothing starts by itself.
"""
from __future__ import annotations

from typing import Any

from . import spec
from .accounts import Part, button, confirm, unreachable, waiting

LOOKS = 5                               # after a press, before its effect shows in the list


def size_words(megabytes: float) -> str:
    """"480 MB", "1.2 GB"."""
    if megabytes < 1000:
        return f"{round(megabytes)} MB"
    return f"{megabytes / 1000:.1f}".removesuffix(".0") + " GB"


class ExtrasPart(Part):
    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.extras: list[dict] | None = None
        self.offline = ""
        self.busy: dict[str, str] = {}              # extra id -> what was pressed
        self.problems: dict[str, str] = {}
        self.looks = 0

    def load(self) -> None:
        super().load()
        self.look()

    def look(self) -> None:
        self.looks = max(0, self.looks - 1)
        self.read("/setup/extras", self._listed, self._unlisted)

    def _unlisted(self, why: str, _status: int) -> None:
        self.offline = why

    def _listed(self, data: dict) -> None:
        self.offline = ""
        self.extras = data.get("extras") or []

    def schedule(self) -> None:
        if self.looks or any(extra["state"] == "getting" for extra in self.extras or ()):
            self.later(1)

    def do_extra_check(self) -> None:
        self.offline = ""
        self.look()
        self.changed()

    def do_extra_act(self, extra_id: str, what: str) -> None:
        if extra_id in self.busy:
            return
        self.asking = ""
        self.busy[extra_id] = what
        self.problems.pop(extra_id, None)

        def done(data: dict) -> None:
            self.busy.pop(extra_id, None)
            self.looks = LOOKS
            self._listed(data)

        def failed(why: str) -> None:
            self.busy.pop(extra_id, None)
            self.problems[extra_id] = why
        self.change("post", f"/setup/extras/{extra_id}", {"action": what}, done, failed)
        self.changed()

    def blocks(self) -> tuple:
        """Empty when this computer has nothing to offer."""
        if self.extras is None:
            if self.offline:
                return (unreachable("Extras", self.offline, "extra_check"),)
            return (waiting("Checking what this computer can use…"),)
        lost = (spec.Note(self.offline, "warn"),) if self.offline else ()
        if not self.extras:
            return lost
        return (*lost, spec.Card(tuple(row for extra in self.extras for row in self._rows(extra)), key="extras"))

    def _rows(self, extra: dict) -> list[Any]:
        name, title, size = extra["id"], extra["title"], size_words(extra["size_mb"])
        if self.asking == f"extra_remove:{name}":
            return [confirm(f"Remove {title}?", f"This frees {size}. You can download it again later.", "Remove",
                            "extra_act", name, "remove")]
        free, state = name not in self.busy, extra["state"]
        rows: list[Any] = []
        if state == "getting":
            fraction = extra["progress"]
            label = f"{round(fraction * 100)}%" if fraction is not None else "Downloading"
            rows.append(spec.Row(title, extra["note"] or f"Downloading {size}.", "muted", (
                spec.Progress(fraction, label), button("Stop", "extra_act", name, "stop", enabled=free)), key=name))
        elif state == "ready":
            rows.append(spec.Row(title, extra["note"] or f"Ready to use. Takes up {size}.", "muted", (
                self._busy(name) or button("Remove", "ask", f"extra_remove:{name}"),), key=name))
        elif state == "failed":
            why = extra["note"] or "The download didn't finish. Check your connection and try again."
            rows.append(spec.Row(title, why, "bad", (
                self._busy(name) or button("Try again", "extra_act", name, "get", style="primary"),), key=name))
        else:
            rows.append(spec.Row(title, f"{extra['detail']} Download size: {size}.", controls=(
                self._busy(name) or button("Download", "extra_act", name, "get"),), key=name))
        if problem := self.problems.get(name):
            rows.append(spec.Note(problem, "bad"))
        return rows

    def _busy(self, name: str) -> spec.Spinner | None:
        what = self.busy.get(name)
        return spec.Spinner({"get": "Starting…", "remove": "Removing…"}.get(what, "Stopping…")) if what else None
