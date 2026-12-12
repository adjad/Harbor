"""Settings › Advanced: how replies are chosen, what Harbor adds to its writing, memory,
the files for looking into a problem, and the pages that have no tab of their own."""
from __future__ import annotations

import json
import os
import platform
import re
from datetime import datetime
from typing import Any

from ...logic import saving
from . import spec
from .general import app_version
from .model import CHECKING, Part

SAMPLING = (("temperature", "Temperature", "How much replies vary. Lower is steadier."),
            ("top_p", "Top-p", "Keeps only the likeliest words, up to this share."),
            ("top_k", "Top-k", "Keeps this many of the likeliest words. 0 means no limit."))
USUAL_LIMITS = {"temperature": [0, 2], "top_p": [0, 1], "top_k": [0, 1000]}
OWN = "Model's own"
RECENT_CHATS = 20
PLACES = (("setup", "Setup", "Go through the first steps again."),
          ("learned", "What Harbor learned", "See it, change it or remove it."),
          ("research", "Research reports", "Longer reports you asked for."))
NOT_SAVED = "The file couldn't be saved there. Choose another folder."


def plain(number: float | int | None) -> str:
    return "" if number is None else f"{number:g}"


def write_private(path: str, data: Any) -> bool:
    """Only this person may read the file: it can hold their chats."""
    try:
        saving.save_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    except OSError:
        return False
    return True


def system_name() -> str:
    try:
        return platform.freedesktop_os_release().get("PRETTY_NAME", "Linux")
    except OSError:
        return platform.system()


def file_name(title: str) -> str:
    words = re.sub(r"[^\w-]+", "-", title.lower())[:40].strip("-")
    return f"harbor-chat-{words or 'log'}.json"


class AdvancedPart(Part):
    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.sampling: dict | None = None
        self.limits = USUAL_LIMITS
        self.unread = ""                            # why sampling couldn't be read
        self.saving = False
        self.resets = 0
        self.bad: dict[str, str] = {}               # a box's own problem
        self.humanizer: bool | None = None          # None: not on this computer
        self.mark: bool | None = None
        self.memory: bool | None = None
        self.chats: list[dict] | None = None
        self.chats_problem = ""
        self.busy = ""                              # the file being put together
        self.file_line, self.file_bad = "", False

    def load(self) -> None:
        self.problems.clear()
        self.file_line = ""
        self._read_sampling()
        self.read("humanizer", "/skills", self._got_skills)
        self.read("mark", "/assistant/mail/drafted-line", self._got_mark)
        self.read("memory", "/memory_saver", self._got_memory)
        if "advanced_chats" in self.open:
            self._read_chats()

    def blocks(self) -> tuple:
        return (spec.Group("Replies", (*self._reply_cards(), self._sampling_block())),
                *self._memory_group(),
                spec.Group("Files for solving a problem", self._files()),
                spec.Group("More pages", (spec.Card(tuple(
                    spec.Row(title, detail, action=("go", page), key=f"go-{page}")
                    for page, title, detail in PLACES), key="places"),)))

    # --- sampling ---------------------------------------------------------------------------

    def _read_sampling(self) -> None:
        def failed(_status: int, says: str) -> None:
            self.unread = says
        self.read("sampling", "/settings/advanced", self._got_sampling, failed)

    def _got_sampling(self, data: dict) -> None:
        untouched = self.sampling is None or self._boxes() == self._saved_boxes()
        self.sampling = {key: (data.get("sampling") or {}).get(key) for key, _, _ in SAMPLING}
        self.limits = {**USUAL_LIMITS, **(data.get("limits") or {})}
        self.unread = ""
        if untouched:
            self._show_saved()

    def _boxes(self) -> dict[str, str]:
        return {key: self.draft(f"advanced_{key}").strip() for key, _, _ in SAMPLING}

    def _saved_boxes(self) -> dict[str, str]:
        return {key: plain(self.sampling[key]) for key, _, _ in SAMPLING}

    def _show_saved(self) -> None:
        for key, text in self._saved_boxes().items():
            self.drafts[f"advanced_{key}"] = text
        self.bad = {}
        self.resets += 1

    def do_advanced_again(self) -> None:
        self.unread = ""
        self._read_sampling()
        self.changed()

    def _sampling_block(self) -> spec.More:
        if self.sampling is None:
            row = spec.Row("Word choice", self.unread or CHECKING, tone="warn" if self.unread else "muted",
                           controls=(spec.Button("Try again", ("advanced_again",)),) if self.unread else ())
            return self._word_choice((spec.Card((row,), key="sampling"),))
        rows: list = []
        for key, title, detail in SAMPLING:
            rows.append(spec.Row(title, detail, controls=(
                spec.Field(f"advanced_{key}", title, OWN, submit=("advanced_sampling",), reset=self.resets),)))
            if key in self.bad:
                rows.append(spec.Note(self.bad[key], "bad"))
        rows += self.note("sampling")
        return self._word_choice((
            spec.Text("An empty box uses the model's own setting.", "footnote"),
            spec.Card(tuple(rows), key="sampling"),
            spec.Controls((
                spec.Button("Save", ("advanced_sampling",), enabled=not self.saving),
                spec.Button("Use the model's own", ("advanced_sampling_reset",), style="link",
                            enabled=not self.saving and any(v is not None for v in self.sampling.values()))))))

    def _word_choice(self, blocks: tuple) -> spec.More:
        return spec.More("How Harbor picks its words", "advanced_words" in self.open,
                         ("more", "advanced_words"), blocks)

    def _number(self, key: str, text: str) -> float | int | None:
        """The box's value; raises ValueError with the line to show."""
        if not text:
            return None
        low, high = self.limits[key]
        whole = key == "top_k"
        try:
            number = int(text) if whole else float(text.replace(",", "."))
        except ValueError:
            number = None
        # Written so that "nan" fails too. Top-p of 0 would leave no words to pick from.
        if number is None or not low <= number <= high or (key == "top_p" and not number > low):
            kind = "a whole number" if whole else "a number"
            raise ValueError(f"Type {kind} above 0, up to {high:g}." if key == "top_p"
                             else f"Type {kind} from {low:g} to {high:g}.")
        return number

    def do_advanced_sampling(self) -> None:
        if self.saving or self.sampling is None:
            return
        self.bad, values = {}, {}
        for key, text in self._boxes().items():
            try:
                values[key] = self._number(key, text)
            except ValueError as error:
                self.bad[key] = str(error)
        if self.bad:
            self.changed()
        else:
            self._save_sampling(values)

    def do_advanced_sampling_reset(self) -> None:
        self._save_sampling({key: None for key, _, _ in SAMPLING})

    def _save_sampling(self, values: dict) -> None:
        self.saving, self.bad = True, {}

        def saved(data: dict) -> None:
            self.saving = False
            self._got_sampling(data)
            self._show_saved()
            self.ctx.notice("Saved. Your next reply uses it.")

        def failed(_says: str) -> None:
            self.saving = False
        self.change("sampling", values, "post", "/settings/advanced", {"sampling": values}, saved, failed)

    # --- what Harbor adds to its writing ----------------------------------------------------

    def _got_skills(self, data: dict) -> None:
        self.humanizer = next((skill.get("enabled") is True for skill in data.get("skills") or []
                               if skill.get("name") == "humanizer"), None)

    def _got_mark(self, data: dict) -> None:
        self.mark = data.get("enabled") is True

    def _reply_cards(self) -> tuple:
        rows: list = []
        if self.humanizer is not None:
            rows += (spec.Row("Write more like a person", "Harbor avoids stock phrases when it drafts for you.",
                              controls=(spec.Switch("Write more like a person", self.wanted(
                                  "humanizer", self.humanizer), ("advanced_humanizer",)),)),
                     *self.note("humanizer"))
        if self.mark is not None:
            rows += (spec.Row("Say when Harbor wrote an email", "Adds a line at the end of emails it drafts.",
                              controls=(spec.Switch("Say when Harbor wrote an email", self.wanted(
                                  "mark", self.mark), ("advanced_mark",)),)), *self.note("mark"))
        return (spec.Card(tuple(rows), key="replies"),) if rows else ()

    def do_advanced_humanizer(self, on: bool) -> None:
        def saved(_data: dict) -> None:
            self.humanizer = on
        self.change("humanizer", on, "post", "/skills/humanizer/enable", {"enabled": on}, saved)

    def do_advanced_mark(self, on: bool) -> None:
        self.change("mark", on, "put", "/assistant/mail/drafted-line", {"enabled": on}, self._got_mark)

    # --- memory -----------------------------------------------------------------------------

    def _got_memory(self, data: dict) -> None:
        """Only where it does something: the service says whether it applies to this engine."""
        self.memory = data.get("save_memory") is True if data.get("applies") is True else None

    def _memory_group(self) -> tuple:
        if self.memory is None:
            return ()
        row = spec.Row("Save memory", "Frees the model's memory when you aren't using Harbor. "
                       "The next reply takes longer to start.", controls=(
                           spec.Switch("Save memory", self.wanted("memory", self.memory), ("advanced_memory",)),))
        return (spec.Group("Memory", (spec.Card((row, *self.note("memory")), key="memory"),)),)

    def do_advanced_memory(self, on: bool) -> None:
        self.change("memory", on, "post", "/memory_saver", {"save_memory": on}, self._got_memory)

    # --- files ------------------------------------------------------------------------------

    def _files(self) -> tuple:
        report = spec.Row("Problem report", "Harbor's version and what works on this computer. No chats.",
                          controls=(spec.Button("Save…", ("advanced_report",), enabled=not self.busy,
                                                hint="Save a problem report"),))
        line = (spec.Note(self.file_line, "bad" if self.file_bad else "muted"),) if self.file_line else ()
        return (spec.Card((report, *line), key="files"),
                spec.More("Save one chat's log", "advanced_chats" in self.open, ("advanced_chats",),
                          self._chat_blocks()))

    def _chat_blocks(self) -> tuple:
        if self.chats_problem:
            return (spec.Card((spec.Row("Recent chats", self.chats_problem, tone="warn", controls=(
                spec.Button("Try again", ("advanced_chats", True)),)),), key="chats"),)
        if self.chats is None:
            return (spec.Spinner("Reading your chats"),)
        if not self.chats:
            return (spec.Empty("No chats yet", "Ask Harbor something first."),)
        rows = tuple(spec.Row(chat["title"], controls=(
            spec.Button("Save…", ("advanced_chat", chat["id"]), enabled=not self.busy,
                        hint=f"Save the log of {chat['title']}"),), key=chat["id"]) for chat in self.chats)
        return (spec.Text("The file holds the whole chat, with anything Harbor read for it. "
                          "Look through it before you share it.", "footnote"), spec.Card(rows, key="chats"))

    def do_advanced_chats(self, is_open: bool) -> None:
        (self.open.add if is_open else self.open.discard)("advanced_chats")
        if is_open:
            self._read_chats()
        self.changed()

    def _read_chats(self) -> None:
        self.chats_problem = ""

        def got(data: dict) -> None:
            self.chats = [{"id": str(c["id"]), "title": str(c.get("title") or "Untitled chat")}
                          for c in data.get("chats") or [] if c.get("id")]

        def failed(_status: int, says: str) -> None:
            self.chats_problem = says
        self.read("chats", f"/chats?limit={RECENT_CHATS}", got, failed)

    def do_advanced_chat(self, chat_id: str) -> None:
        title = next((c["title"] for c in self.chats or [] if c["id"] == chat_id), "")

        def got(data: dict) -> None:
            if data.get("ok") is not True:
                self._file_failed("That chat isn't on this computer any more.")
                return
            self._save("Save the chat's log", file_name(title), {
                **self._about(), "chat": data.get("session"), "turns": data.get("turns") or []})
        self._gather(f"/sessions/{chat_id}", got)

    def do_advanced_report(self) -> None:
        def got(data: dict) -> None:
            self._save("Save the problem report", "harbor-problem-report.json", {
                **self._about(), "checks": data.get("checks") or [], "tools": data.get("tools") or {}})
        self._gather("/linux/capabilities", got)

    def _about(self) -> dict:
        shell = self.ctx.shell
        return {"harbor": app_version(), "saved_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "system": system_name(), "kernel": platform.release(), "processor": platform.machine(),
                "desktop": os.environ.get("XDG_CURRENT_DESKTOP", ""), "surface": shell.surface().get("rung", "")}

    def _gather(self, path: str, got) -> None:
        if self.busy:
            return
        self.busy, self.file_line = path, ""
        self.changed()
        self.get(path, got, self._file_failed)

    def _file_failed(self, says: str) -> None:
        self.busy, self.file_line, self.file_bad = "", says, True

    def _save(self, title: str, name: str, data: dict) -> None:
        def chosen(path: str | None) -> None:
            self.busy = ""
            if path:
                self.file_bad = not write_private(path, data)
                self.file_line = NOT_SAVED if self.file_bad else f"Saved to {path}."
            self.changed()
        self.ctx.save_file(title, name, chosen)
