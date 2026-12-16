"""What the Settings page shows: five sections, one at a time.

Each section is a part with `blocks()`, `load()` and, when it has something to stop,
`leave()`. A section is made the first time it is opened and read again every time it
is shown, so a change made elsewhere (Ask, setup) is never out of date here.

`Part` is what the sections share: reading one route, and changing one setting at once.
IMPORTANT: a change shows straight away, but only what the service answered is kept as
true. One change per setting travels at a time and the last press wins, so quick presses
can't arrive out of order, and a refusal puts back what the service last confirmed.
"""
from __future__ import annotations

from typing import Any, Callable

from . import spec

SECTIONS = (("general", "General"), ("brief", "Brief"), ("models", "Models"),
            ("privacy", "Privacy"), ("advanced", "Advanced"))
SECTION_KEY = "harbor.quickSettings.section"
CHECKING = "Checking…"


class Part(spec.Model):
    """One section, or a piece of one. `problems` holds one line per setting."""

    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.problems: dict[str, str] = {}
        self._wanted: dict[str, Any] = {}           # shown, not confirmed yet
        self._sending: set[str] = set()
        self._waiting: dict[str, tuple] = {}        # the newest change behind one being sent
        self._changes: dict[str, int] = {}
        self._reads: dict[str, int] = {}

    def blocks(self) -> tuple:
        raise NotImplementedError

    def load(self) -> None:
        """Read what this section shows."""

    def leave(self) -> None:
        """The section went out of sight."""

    def view(self) -> spec.View:
        """The part on a page of its own."""
        return spec.View(body=self.blocks())

    def wanted(self, key: str, confirmed: Any) -> Any:
        return self._wanted.get(key, confirmed)

    def read(self, key: str, path: str, done: Callable[[dict], None],
             failed: Callable[[int, str], None] | None = None) -> None:
        """Read what belongs to one setting. An older answer, or one that set out before a
        change to the same setting, is dropped."""
        self._reads[key] = turn = self._reads.get(key, 0) + 1
        changes = self._changes.get(key, 0)

        def answer(status: int, data: Any) -> None:
            if self._reads[key] != turn or self._changes.get(key, 0) != changes:
                return
            if 200 <= status < 300 and isinstance(data, dict):
                done(data)
            elif failed:
                failed(status, spec.problem(status, data))
            self.changed()
        self.ctx.api.get(path, None, answer)

    def change(self, key: str, value: Any, method: str, path: str, body: dict,
               confirm: Callable[[dict], None], failed: Callable[[str], None] | None = None) -> None:
        """Show `value` now and send it. `confirm` gets the service's answer."""
        self._changes[key] = self._changes.get(key, 0) + 1
        self._wanted[key] = value
        self.problems.pop(key, None)
        job = (method, path, body, confirm, failed)
        if key in self._sending:
            self._waiting[key] = job
        else:
            self._send(key, job)
        self.changed()

    def _send(self, key: str, job: tuple) -> None:
        method, path, body, confirm, failed = job
        self._sending.add(key)

        def answer(status: int, data: Any) -> None:
            self._sending.discard(key)
            ok = 200 <= status < 300 and isinstance(data, dict) and data.get("ok") is not False
            if ok:
                confirm(data)
            if key in self._waiting:
                self._send(key, self._waiting.pop(key))
                return
            self._wanted.pop(key, None)
            if not ok:
                self.problems[key] = spec.problem(status, data)
                if failed:
                    failed(self.problems[key])
            self.changed()
        getattr(self.ctx.api, method)(path, body, answer)

    def note(self, key: str) -> tuple:
        """The setting's problem, to go under its row."""
        return (spec.Note(self.problems[key], "bad"),) if key in self.problems else ()


def _general(ctx):
    from .general import GeneralPart
    return GeneralPart(ctx)


def _brief(ctx):
    from .brief import BriefPart
    return BriefPart(ctx)


def _models(ctx):
    from .models import ModelsPart
    return ModelsPart(ctx)


def _privacy(ctx):
    from .privacy import PrivacyPart
    return PrivacyPart(ctx)


def _advanced(ctx):
    from .advanced import AdvancedPart
    return AdvancedPart(ctx)


MAKERS: dict[str, Callable[[Any], spec.Model]] = {
    "general": _general, "brief": _brief, "models": _models, "privacy": _privacy, "advanced": _advanced}


# Names other pages link to that are no section of their own here: all of them are accounts.
ALSO = dict.fromkeys(("accounts", "calendar", "reminders", "notes", "mail"), "privacy")


class SettingsModel(spec.Model):
    def __init__(self, ctx: Any, makers: dict[str, Callable[[Any], spec.Model]] | None = None):
        super().__init__(ctx)
        self._makers = {**MAKERS, **(makers or {})}
        self._made: dict[str, spec.Model] = {}
        self._shown = False
        saved = ctx.setting(SECTION_KEY)
        self.section = saved if saved in MAKERS else "general"
        ctx.on_show(self._on_show)
        ctx.on_hide(self._on_hide)
        ctx.events.on("was_reset", self._was_reset)

    def _was_reset(self, data: dict) -> None:
        """Nothing read or typed before the reset is shown again, or saved in the window's settings
        again. Only how the reset ended is kept."""
        privacy = self._made.get("privacy")
        if privacy and isinstance(data.get("left"), list):     # None: it has only begun
            privacy.was_reset(data["left"])
        self._leave()
        self._made.clear()
        self.parts.clear()
        self.drafts.clear()
        self.open.clear()
        self.asking = ""
        if privacy:
            self._made["privacy"] = self.adopt(self._makers["privacy"](self.ctx))
            self._made["privacy"].said["reset"] = privacy.said["reset"]
        if self._shown:
            self._part().load()
        self.changed()

    def _on_show(self) -> None:
        self._shown = True
        asked = self.ctx.args.get("section")
        asked = ALSO.get(asked, asked)
        if asked in MAKERS:
            self._turn_to(asked)
        self._part().load()
        self.changed()

    def _on_hide(self) -> None:
        self._shown = False
        self.asking = ""
        self._leave()
        self.changed()                          # a key or password box is emptied only by a redraw

    def open_at(self, section: str) -> None:
        """Show one section; a name this page doesn't have changes nothing."""
        if section not in MAKERS or section == self.section:
            return
        self._turn_to(section)
        if self._shown:
            self._part().load()
        self.changed()

    def do_section(self, section: str) -> None:
        self.open_at(section)

    def _turn_to(self, section: str) -> None:
        if section != self.section:
            self._leave()
            self.asking = ""
            self.section = section
            self.ctx.save_setting(SECTION_KEY, section)

    def _leave(self) -> None:
        leave = getattr(self._made.get(self.section), "leave", None)
        if leave:
            leave()

    def _part(self) -> spec.Model:
        if self.section not in self._made:
            self._made[self.section] = self.adopt(self._makers[self.section](self.ctx))
        return self._made[self.section]

    def view(self) -> spec.View:
        return spec.View(top=(spec.Tabs(SECTIONS, self.section, ("section",)),), body=self._part().blocks())
