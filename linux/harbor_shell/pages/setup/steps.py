"""What setup's own steps show and do: the model, this computer, the tabs, and the first question.

Each is a part of SetupModel (model.py) with `blocks()` and, where it reads something,
`load()` and `leave()`. None of them can stop a person from going on.
"""
from __future__ import annotations

import re
from collections import deque
from time import monotonic as clock
from typing import Any, Callable

from harbor_shell.client import TurnState
from harbor_shell.pages.settings import spec
from harbor_shell.pages.settings.accounts import Part, button
from harbor_shell.pages.settings.extras import size_words
from harbor_shell.pages.settings.general import EXTRA_TABS, MOST_TABS, TABS_KEY, chosen_tabs
from harbor_shell.pages.settings.models import (LOOKS, MOVING, RETRYING, download_size, gigabytes, no_room, pace,
                                                plain_error)

PRIVACY = "https://github.com/adjad/Harbor/blob/main/PRIVACY.md"
POLL, AGAIN = 2, 30                     # seconds: while something moves, and after a failed download
SLOW_START = 30                         # unanswered polls before setup says Harbor is slow: a minute
PACE_LOOKS, PACE_SECONDS = 15, 8        # how much of the download its time left is worked out from
# Failures that asking again can't help: a full disk, and a file that isn't the right one.
NO_SPACE = "There isn't enough free space on this computer. Free some space, then try again."


class Outbox:
    """Saves, sent one at a time and in order, because the service reads, changes and writes
    one file. What the service didn't answer waits for the next `flush`. A newer save with the
    same key takes an older one's place."""

    def __init__(self, ctx: Any, changed: Callable[[], None]):
        self.ctx, self._changed = ctx, changed
        self._jobs: list[tuple] = []
        self._sending = self._dropped = False
        self.stuck = False
        self.refused = ""                       # the service's reason for turning one down

    @property
    def busy(self) -> bool:
        return self._sending or bool(self._jobs)

    def add(self, method: str, path: str, body: dict, *, key: str = "",
            done: Callable[[dict], None] | None = None) -> None:
        self._jobs = [job for job in self._jobs if not key or job[0] != key]
        self._jobs.append((key, method, path, body, done))
        self.refused = ""
        self.flush()

    def drop(self) -> None:
        """Harbor was reset: nothing waiting is sent, and an answer on its way counts for nothing."""
        self._dropped = True
        self._jobs.clear()

    def flush(self) -> None:
        if self._sending or not self._jobs:
            return
        self._sending = True
        job = self._jobs.pop(0)
        key, method, path, body, done = job

        def answer(status: int, data: Any) -> None:
            self._sending = False
            if self._dropped:
                return
            if status == 0 or status >= 500:
                if not key or all(other[0] != key for other in self._jobs):
                    self._jobs.insert(0, job)
                self.stuck = True
            else:
                self.stuck = False
                if 200 <= status < 300:
                    if done and isinstance(data, dict):
                        done(data)
                else:
                    self.refused = spec.problem(status, data)
                self.flush()
            self._changed()
        getattr(self.ctx.api, method)(path, body, answer)


# --- the model ------------------------------------------------------------------------------

def plain_reason(text: Any, otherwise: str) -> str:
    """The service's sentence, unless it speaks of another system."""
    text = str(text or "").strip()
    return otherwise if not text or re.search(r"\b(macs?|macos|omlx|terminal)\b", text, re.I) else text


def time_left(seconds: float) -> str:
    if seconds < 60:
        return "less than a minute left"
    minutes = round(seconds / 60)
    if minutes < 60:
        return "about a minute left" if minutes == 1 else f"about {minutes} minutes left"
    return f"about {minutes / 60:.1f} hours left"


class Brain(Part):
    """The model that answers: what this computer can run, and its download.

    The service owns the rest: it switches to a finished download, tests the device and
    resumes what stopped. `phase()` is the one word everything here is drawn from:
    starting | ready | get | asking | downloading | offline | stopped | failed | none
    """

    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.engine: dict[str, Any] | None = None       # GET /engine/linux
        self.remote: dict[str, Any] | None = None       # GET /setup/status, for the provider only
        self.chosen = ""                        # what the person picked: local | cloud
        self.model_id = ""                      # the download being followed
        self.busy = ""                          # download | stop | test: a press being sent
        self.failure = ""                       # why a press didn't work
        self.offline = False
        self.looks = 0                          # after a change, before its effect shows
        self._held = 0                          # bytes there when the connection was lost
        self._silent = 0                        # looks in a row with no answer
        self._asked_remote = False
        self._pace: deque[tuple[float, int]] = deque(maxlen=PACE_LOOKS)

    # --- reading ----------------------------------------------------------------------------

    def load(self) -> None:
        super().load()
        self.refresh()

    def refresh(self) -> None:
        self._asked_remote = False
        self._read()

    def look(self) -> None:
        if self._again():
            self._download()
        else:
            self._read()

    def _read(self) -> None:
        self.looks = max(0, self.looks - 1)
        if not self._asked_remote:
            self.read("/setup/status", self._got_remote, self._no_remote)
        self.read("/engine/linux", self._known, self._unknown)

    def _got_remote(self, data: dict) -> None:
        self.remote, self._asked_remote = data, True

    def _no_remote(self, _why: str, _status: int) -> None:
        self.remote = self.remote or {}

    def _unknown(self, _why: str, _status: int) -> None:
        self._silent += 1

    def _known(self, data: dict) -> None:
        was_moving = self._moving()
        self.engine, self._silent = data, 0
        job = self._job()
        state, arrived = job.get("state"), job.get("done_bytes") or 0
        if was_moving and state not in MOVING:
            self.looks = LOOKS                  # the speed test starts a moment after the last byte
        if state == "failed":
            self.offline, self._held, self.looks = job.get("reason") == "offline", arrived, 0
        elif job and (state not in MOVING or arrived > self._held):
            self.offline = False                # it moves again, or ended another way
        if state in MOVING:
            self.model_id, self.failure = job["id"], ""
        elif state == "done":
            self.model_id = ""
        if state != "downloading" or (self._pace and arrived < self._pace[-1][1]):
            self._pace.clear()
        if state == "downloading":
            self._pace.append((clock(), arrived))

    def schedule(self) -> None:
        self.rest()                             # the newest answer decides when to look next
        if self.busy:
            return
        if self.engine is None or self._silent or self.looks or self._moving() or self._testing():
            self.later(POLL)
        elif self._again() or not self._asked_remote:
            self.later(AGAIN)

    # --- what is known ----------------------------------------------------------------------

    def _models(self) -> list[dict]:
        return (self.engine or {}).get("models") or []

    def _job(self) -> dict:
        """The download under way, else the last one of the model this is about. The list also
        holds downloads that aren't models."""
        ids = {model["id"] for model in self._models()}
        jobs = [job for job in (self.engine or {}).get("downloads") or [] if job["id"] in ids]
        moving = next((job for job in jobs if job["state"] in MOVING), None)
        return moving or next((job for job in jobs if job["id"] == self._model()), {})

    def _moving(self) -> bool:
        return self._job().get("state") in MOVING

    def _again(self) -> bool:
        """Whether to ask for the download again without a press: only the connection mends by itself."""
        return self.offline and not self._moving() and not self._remote_only()

    def _why(self) -> str:
        error = self._job().get("error") or ""
        if error.startswith("["):               # the system's own words, not a sentence
            return NO_SPACE if self._job().get("reason") == "full" else "Something went wrong on the way."
        return plain_reason(plain_error(error), "Something went wrong on the way.")

    def _model(self) -> str:
        return self.model_id or ((self.engine or {}).get("recommended") or {}).get("model") or ""

    def _row_of(self, model: str) -> dict:
        return next((row for row in self._models() if row["id"] == model), {})

    def _in_use(self) -> dict:
        return next((row for row in self._models() if row["installed"] and row["in_use"]), {})

    def label(self) -> str:
        return self._row_of(self._job().get("id") or self._model()).get("label") or "the model"

    def _device(self) -> dict:
        return (self.engine or {}).get("device") or {}

    def _testing(self) -> bool:
        return self._device().get("state") == "testing"

    def _remote_only(self) -> bool:
        return bool((self.remote or {}).get("remote_only"))

    @property
    def ready(self) -> bool:
        return self._remote_only() or bool(self._in_use())

    def phase(self) -> str:
        if self.ready:
            return "ready"
        if self.engine is None or self.remote is None:
            return "starting"
        if self.offline:
            return "offline"
        if self.busy == "download":
            return "asking"
        state = self._job().get("state")
        if state in MOVING or (state == "done" and self.looks):
            return "downloading"
        if self.failure or state == "failed":
            return "failed"
        if state == "cancelled":
            return "stopped"
        return "get" if self.engine["local"] and self._model() else "none"

    def choice(self) -> str:
        """local | cloud"""
        if self.chosen:
            return self.chosen
        phase = self.phase()
        slow = phase == "get" and self._device().get("recommend") == "cloud"
        return "cloud" if phase == "none" or slow or self._remote_only() else "local"

    # --- what it shows ----------------------------------------------------------------------

    def device_row(self) -> tuple:
        """Its speed is known once a model is here and was tested; before that, only its name."""
        device = self._device()
        name, speed = device.get("name"), device.get("tokens_per_second")
        if not name or self._remote_only() or self.phase() == "none":
            return ()
        if self.busy == "test" or self._testing():
            return (spec.Row(name, "Testing how fast it is…", controls=(spec.Spinner("Testing"),), key="device"),)
        detail = plain_reason(plain_error(device.get("detail") or ""), "")
        if device.get("state") == "failed":
            return (spec.Row("The model didn't start", detail or "Test it again, or use a cloud provider.", "warn",
                             (button("Test again", "brain_test"),), key="device"),)
        if device.get("recommend") == "cloud":
            detail = detail or plain_reason(device.get("why"), "")
        return (spec.Row(f"Runs on {name}", f"Writes {pace(speed)}. {detail}".strip() if speed else detail,
                         key="device"),)

    def local_rows(self) -> tuple:
        return getattr(self, f"_show_{self.phase()}")()

    def _row(self, title: str, detail: str = "", *controls: Any, tone: str = "plain") -> spec.Row:
        return spec.Row(title, detail, tone, controls, key="model")

    def _show_starting(self) -> tuple:
        if self._silent < SLOW_START:
            return (self._row("Starting Harbor…", "This can take a minute the first time.",
                              spec.Spinner("Starting")),)
        return (self._row("Harbor is slow to start", self.failure or "Start it again, or keep waiting.",
                          button("Start again", "brain_restart", style="primary")),)

    def _broken(self) -> bool:
        """A model is here, but the engine couldn't run it."""
        return not self._remote_only() and self._device().get("state") == "failed"

    def _show_ready(self) -> tuple:
        if self._remote_only():
            where = (self.remote.get("remote_model") or {}).get("provider") or "your cloud provider"
            return (self._row("Harbor is ready to answer", f"It answers through {where}."),)
        if self._broken():
            return ()                           # the device's row says so
        says = f"It uses {self._in_use()['label']}, on this computer."
        if self._moving() or self.offline:
            says += " The rest of the download is still on its way."
        elif self._job().get("state") == "failed":
            says += f" The rest of the download stopped. {self._why()}"
        return (self._row("Harbor is ready to answer", says),)

    def _get_button(self, label: str, style: str = "primary") -> spec.Button:
        return button(label, "brain_get", style=style)

    def _offer_detail(self) -> str:
        row = self._row_of(self._model())
        once = f"{gigabytes(download_size(self.engine, row))}, downloaded once. " if row else ""
        return once + "It runs here, so your mail and files stay here."

    def _show_get(self) -> tuple:
        row = self._row_of(self._model())
        short = no_room(self.engine, row) if row else ""
        return (self._row(f"Download {self.label()}", f"{short} Free some space first." if short else
                          self._offer_detail(), self._get_button("Download"), tone="warn" if short else "plain"),)

    def _show_asking(self) -> tuple:
        return (self._row(f"Download {self.label()}", self._offer_detail(),
                          spec.Spinner("Starting the download")),)

    def _fraction(self) -> float | None:
        """None while it waits for its turn or is checked."""
        job = self._job()
        if job.get("state") != "downloading" or not job.get("total_bytes"):
            return None
        return min(1.0, job["done_bytes"] / job["total_bytes"])

    def _show_downloading(self) -> tuple:
        job, stopping = self._job(), self.busy == "stop"
        stop = button("Stop", "brain_stop", enabled=not stopping)
        return (self._row(f"Downloading {self.label()}", self._progress_words(job),
                          spec.Progress(self._fraction()), *((stop,) if self._moving() else ())),)

    def _progress_words(self, job: dict) -> str:
        if job["state"] == "waiting":
            return "Waiting for another download."
        if job["state"] != "downloading":
            return "Checking the files…"
        if job.get("retrying"):
            return RETRYING
        done, total = job["done_bytes"], job["total_bytes"]
        words = f"{size_words(done / 1e6)} of {size_words(total / 1e6)}"
        if len(self._pace) > 1:
            (began, first), (now, last) = self._pace[0], self._pace[-1]
            if now - began >= PACE_SECONDS and last > first:
                words += f", {time_left((total - done) * (now - began) / (last - first))}"
        return words

    def _show_offline(self) -> tuple:
        trying = self.busy or self._moving()
        return (self._row("Waiting for the internet",
                          "Harbor needs this download, or a cloud provider, to answer. "
                          "It goes on by itself when you're back online.",
                          *(() if trying else (self._get_button("Try now", "pill"),)), tone="warn"),)

    def _show_stopped(self) -> tuple:
        return (self._row("You stopped the download", "It goes on from where it was.",
                          self._get_button("Resume")),)

    def _show_failed(self) -> tuple:
        return (self._row("The download stopped", self.failure or self._why(), self._get_button("Try again"),
                          tone="warn"),)

    def _show_none(self) -> tuple:
        return (self._row("This computer can't run a model", self.engine.get("no_local_reason")
                          or "A cloud provider can answer instead."),)

    def line(self) -> Any:
        """How the model is doing, in one quiet line under the later steps."""
        phase, label = self.phase(), self.label()
        if phase == "downloading":
            fraction = self._fraction()
            doing = "Checking" if self._job()["state"] in ("checking", "done") else "Downloading"
            return spec.Progress(fraction, f"{doing} {label}"
                                 + (f", {int(fraction * 100)}%" if fraction is not None else ""))
        says = {"starting": "Starting Harbor…", "ready": "" if self._broken() else "Harbor is ready to answer.",
                "asking": f"Starting the {label} download…",
                "offline": "The download is waiting for the internet."}.get(phase)
        if says:
            return spec.Text(says, "footnote", "muted")
        says = {"stopped": "The download is stopped.", "failed": "The download stopped.",
                "ready": "The model didn't start."}.get(phase, "Harbor can't answer yet.")
        return spec.Controls((spec.Text(says, "footnote", "warn"),
                              button("Choose a model" if phase in ("get", "none") else "See why",
                                     "step_open", "model", style="link")))

    # --- presses ----------------------------------------------------------------------------

    def choose(self, where: str) -> None:
        self.chosen = where
        self.changed()

    def do_brain_restart(self) -> None:
        self._silent = 0

        def restarted(problem: str) -> None:
            self.failure = problem or ""
            self._silent = SLOW_START if problem else 0
            self.refresh()
            self.changed()
        self.ctx.shell.restart_service(restarted)
        self.changed()

    def do_brain_get(self) -> None:
        self.failure = ""
        self._download()

    def _download(self) -> None:
        def failed(why: str) -> None:
            if not self.offline:
                self.failure = plain_reason(why, "That didn't work. Try again.")
        if model := self._job().get("id") or self._model():
            self._send("download", "download", {"model": model}, failed)

    def do_brain_stop(self) -> None:
        if job := self._job():
            self._send("stop", "download/stop", {"id": job["id"]}, self._say)

    def do_brain_test(self) -> None:
        self._send("test", "test", {}, self._say)

    def _say(self, why: str) -> None:
        self.ctx.notice(plain_reason(why, "That didn't work. Try again."), bad=True)

    def _send(self, what: str, path: str, body: dict, failed: Callable[[str], None]) -> None:
        if self.busy:
            return
        self.rest()
        self.busy = what

        def done(data: dict) -> None:
            self.busy, self.looks = "", LOOKS
            self._known(data)

        def refused(why: str) -> None:
            self.busy = ""
            failed(why)
        self.change("post", f"/engine/linux/{path}", body, done, refused)
        self.changed()


# --- this computer --------------------------------------------------------------------------

def split_keys(keys: Any) -> tuple[str, ...]:
    return tuple(key for key in str(keys or "").split("+") if key)


def command_in(row: dict) -> tuple[str, str]:
    """(sentence, command) for something missing. A command is in backticks inside the sentence."""
    detail, command = str(row.get("text") or ""), ""
    if found := re.search(r"`([^`]+)`", detail):
        command = found.group(1)
        detail = re.sub(r"\s*:?\s*`[^`]+`\s*\.?$", ":", detail).replace("`", "")
    return detail, command


class Computer(spec.Model):
    SHOWN = 2                                   # missing things listed before "more"

    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.surface = ""
        self.key: dict[str, Any] = {}
        self.extension: dict[str, Any] = {}
        self.installing = False
        self.problem = ""
        self.rows: list[dict] = []
        self.checking = False
        self._read = 0

    def load(self) -> None:
        shell = self.ctx.shell
        self.surface = str(shell.surface().get("sentence") or "")
        self.key = next((key for key in shell.hotkeys() if key.get("id") == "ask"), {})
        self.extension = shell.extension()
        self.checking = True
        self._read += 1
        turn = self._read

        def answer(status: int, data: Any) -> None:
            if turn != self._read:
                return
            self.checking = False
            if 200 <= status < 300 and isinstance(data, dict):
                self.rows = [row for row in data.get("checks") or [] if isinstance(row, dict) and row.get("name")]
            self.changed()
        self.ctx.api.get("/setup/computer", None, answer)
        self.changed()

    def keys(self) -> tuple[str, ...]:
        """The keys that open Harbor, when they work."""
        return split_keys(self.key.get("keys")) if self.key.get("state") == "on" else ()

    def blocks(self) -> tuple:
        missing = [row for row in self.rows if row.get("state") in ("limited", "missing")]
        return (spec.Card((spec.Row("How it opens", self.surface), *self._key_rows(), *self._extension_rows()),
                          key="open"), *self._missing(missing), *self._reach(bool(missing)))

    def _key_rows(self) -> tuple:
        if not self.key:
            return ()
        state, detail = self.key.get("state"), str(self.key.get("detail") or "")
        keys = split_keys(self.key.get("keys"))
        change = spec.Button("Choose keys" if state == "off" else "Change", ("computer_keys",))
        shown = (spec.Keys(keys),) if keys and state != "off" else ()
        if state == "manual":
            says = f"{'Add this line to' if detail else 'Set these in'} your desktop's settings."
            row = spec.Row("Shortcut", says, controls=(*shown, change), key="keys")
            return (row, *self._command(detail, "keys"))
        says = {"failed": f"These keys didn't work. {detail}".strip(), "off": "No keys yet."}.get(state, "")
        return (spec.Row("Shortcut", says, "warn" if state == "failed" else "plain",
                         (*shown, change), key="keys"),)

    @staticmethod
    def _command(command: str, name: str) -> tuple:
        if not command:
            return ()
        return (spec.Controls((spec.Text(command, "mono", selectable=True),
                               spec.Button("Copy", ("computer_copy", name)))),)

    def _extension_rows(self) -> tuple:
        state = self.extension
        if not state.get("offered") or (state.get("enabled") and not state.get("needs_logout")):
            return ()
        button: Any = spec.Button("Turn on" if state.get("installed") else "Add", ("computer_extension",))
        says = "Opens Harbor at the top of your screen. You log out and back in once."
        if self.installing:
            button = spec.Spinner("Adding")
        elif state.get("needs_logout"):
            button, says = None, "Added. Log out and back in to start using it."
        problem = (spec.Note(self.problem, "warn"),) if self.problem else ()
        return (spec.Row("GNOME extension", says, controls=(button,) if button else (), key="extension"), *problem)

    def _missing(self, missing: list[dict]) -> tuple:
        if not missing:
            return ()
        first, rest = missing[:self.SHOWN], missing[self.SHOWN:]
        more = (spec.More(f"{len(rest)} more", "computer_rest" in self.open, ("more", "computer_rest"),
                          (spec.Card(self._missing_rows(rest), key="rest"),)),) if rest else ()
        again = (spec.Spinner("Checking") if self.checking
                 else spec.Button("Check again", ("computer_check",), "link"))
        return (spec.Group("Worth adding", (spec.Card(self._missing_rows(first), key="missing"), *more,
                                            spec.Controls((again,)))),)

    def _missing_rows(self, rows: list[dict]) -> tuple:
        shown: list[Any] = []
        for row in rows:
            detail, command = command_in(row)
            shown += [spec.Row(str(row["name"]), detail), *self._command(command, str(row["name"]))]
        return tuple(shown)

    def _reach(self, tucked: bool) -> tuple:
        found = [str(row["name"]) for row in self.rows if row.get("state") == "ok"]
        rows = [spec.Row("Can read",
                         "Any file your account can open. There is no separate permission for each app."),
                spec.Row("Asks first", "Seeing your screen, and starting by itself.")]
        if found:
            names = ", ".join(found[:6]) + (f" and {len(found) - 6} more" if len(found) > 6 else "")
            rows.append(spec.Row("Found here", f"{names}."))
        card = spec.Card(tuple(rows), key="reach")
        if tucked:                              # what is missing matters more, and both don't fit
            return (spec.More("What Harbor can reach", "computer_reach" in self.open, ("more", "computer_reach"),
                              (card,)),)
        return (spec.Group("What Harbor can reach", (card,)),)

    def do_computer_keys(self) -> None:
        self.ctx.shell.set_hotkey("ask", self._new_keys)

    def _new_keys(self, row: dict) -> None:
        if isinstance(row, dict) and row.get("id") == "ask":
            self.key = row
        self.changed()

    def do_computer_copy(self, name: str) -> None:
        if name == "keys":
            command = str(self.key.get("detail") or "")
        else:
            command = next((command_in(row)[1] for row in self.rows if row["name"] == name), "")
        if command:
            self.ctx.copy(command)
            self.ctx.notice("Copied.")

    def do_computer_check(self) -> None:
        self.load()

    def do_computer_extension(self) -> None:
        if self.installing:
            return
        self.installing, self.problem = True, ""
        self.changed()
        self.ctx.shell.install_extension(self._installed)

    def _installed(self, problem: str) -> None:
        self.installing, self.problem = False, problem or ""
        self.extension = self.ctx.shell.extension()
        self.surface = str(self.ctx.shell.surface().get("sentence") or "")
        self.changed()


# --- the tabs -------------------------------------------------------------------------------

TAB_LINES = {"study": "School work, guides and quizzes.", "meet": "Meeting notes and action items.",
             "ideate": "Brainstorm and sketch out ideas."}


class TabChoice(spec.Model):
    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.tabs = chosen_tabs(None)

    def load(self) -> None:
        self.tabs = chosen_tabs(self.ctx.setting(TABS_KEY))
        self.changed()

    def blocks(self) -> tuple:
        full = len(self.tabs) >= MOST_TABS
        rows = tuple(spec.Row(title, TAB_LINES[tab], controls=(
            spec.Switch(title, tab in self.tabs, ("tabs_set", tab), enabled=tab in self.tabs or not full),))
            for tab, title in EXTRA_TABS)
        notes = []
        if full:
            left = " or ".join(title for tab, title in EXTRA_TABS if tab not in self.tabs)
            notes.append(f"To add {left}, turn one off first.")
        if "study" in self.tabs:
            notes.append("Study writes with a cloud model, using your own key.")
        if "meet" in self.tabs:
            notes.append("Meet listens only when you start it.")
        return (spec.Card(rows, key="tabs"), *(spec.Text(note, "footnote", "muted") for note in notes))

    def do_tabs_set(self, tab: str, on: bool) -> None:
        left = tuple(t for t in self.tabs if t != tab)
        if not on or len(left) < MOST_TABS:
            self.tabs = left + ((tab,) if on else ())
            self.ctx.save_setting(TABS_KEY, list(self.tabs))
        self.changed()

    def keep(self) -> None:
        """Going on with what is shown is a choice too."""
        self.ctx.save_setting(TABS_KEY, list(self.tabs))


# --- the first question ---------------------------------------------------------------------

QUESTION = "try.question"
CALENDARS, MAIL = {"google", "microsoft", "caldav"}, {"google", "microsoft", "imap"}


class FirstQuestion(spec.Model):
    """How Harbor opens, three things to try, and the first answer."""

    def __init__(self, ctx: Any, brain: Brain, computer: Computer):
        super().__init__(ctx)
        self.brain, self.computer = brain, computer
        self.connected: set[str] = set()
        self.asked = ""
        self.first = True
        self.turn = TurnState()
        self.note = ""
        self.stream: Any = None
        self.resets = 0

    def forget(self) -> None:
        self._end("")
        self.asked, self.turn, self.first, self.connected = "", TurnState(), True, set()

    def load(self) -> None:
        self.computer.load()                    # the shortcut may have changed
        self.get("/setup/accounts", self._got_accounts, lambda _says: None)

    def _got_accounts(self, data: dict) -> None:
        self.connected = {str(kind.get("id")) for kind in data.get("kinds") or []
                          if any(a.get("state") == "ok" for a in kind.get("accounts") or [])}

    def prompts(self) -> tuple[str, ...]:
        """Questions only: pressing one sends it, so none of them changes anything."""
        yours = (("What's on my calendar today?",) if self.connected & CALENDARS else ()) + (
            ("Any emails I need to reply to?",) if self.connected & MAIL else ())
        return (*yours, "What can you do?", "What's 18% of 2,340?", "Is my data private?")[:3]

    def blocks(self) -> tuple:
        return (self._open_card(), *(self._chat() if self.asked else self._try()), self._box())

    def _open_card(self) -> spec.Card:
        keys = self.computer.keys()
        return spec.Card((spec.Row("Press these keys to open Harbor" if keys else "To open Harbor",
                                   self.computer.surface, controls=(spec.Keys(keys),) if keys else ()),),
                         key="open")

    def _try(self) -> tuple:
        ready = self.brain.ready
        head = "Try one now" if ready else "Try one when the model is ready"
        buttons = tuple(spec.Button(text, ("try_ask", index), enabled=ready)
                        for index, text in enumerate(self.prompts()))
        wait = () if ready else (self.brain.line(),)
        return (spec.Group(head, (*wait, spec.Controls(buttons)), key="try"),)

    def _chat(self) -> tuple:
        text, note = self.turn.answer.strip(), self.note
        if self.stream and not text and self.first:
            note = "The first answer takes the longest."
        return (spec.Bubble("me", self.asked, key="question"),
                spec.Bubble("harbor", text, self.stream is not None, note, key="answer"))

    def _box(self) -> spec.Composer:
        ready = self.brain.ready
        return spec.Composer(QUESTION, "Ask your first question" if not self.asked else "Ask another",
                             ("try_send",), ("try_stop",) if self.stream else None, enabled=ready,
                             reset=self.resets)

    def do_try_ask(self, index: int) -> None:
        self._ask(self.prompts()[index])

    def do_try_send(self) -> None:
        if text := self.draft(QUESTION).strip():
            self._ask(text)

    def _ask(self, text: str) -> None:
        if self.stream or not self.brain.ready:
            return
        session = self.turn.session_id
        self.take(QUESTION)
        self.resets += 1
        self.first = not self.asked
        self.asked, self.note, self.turn = text, "", TurnState(session_id=session)
        turn = self.turn
        body = {"prompt": text, "debug": False, **({"session_id": session} if session else {})}
        self.stream = self.ctx.api.stream("/agent", body, lambda event: self._event(turn, event),
                                          lambda status, data: self._done(turn, status, data))
        self.changed()

    def _event(self, turn: TurnState, event: dict) -> None:
        if turn is not self.turn or not self.stream:
            return
        if event.get("type") == "confirm":
            # Nothing is allowed from here: the answer stops and the request lapses.
            self._end("That needs your OK first. Ask it again in Ask.")
        elif turn.apply(event) in ("answer", "error", "done"):
            if turn.finished:
                self._end(self._last_word(turn))
        self.changed()

    @staticmethod
    def _last_word(turn: TurnState) -> str:
        if turn.error:
            return plain_reason(turn.error, "That didn't work. Ask again.")
        if not turn.finished:
            return "The answer was cut short. Ask again."
        return "" if turn.answer.strip() else "Harbor had no answer. Try asking another way."

    def _done(self, turn: TurnState, status: int, data: Any) -> None:
        if turn is not self.turn or not self.stream:
            return
        self.stream = None
        started = turn.answer.strip() or turn.session_id
        self.note = self._last_word(turn) if 200 <= status < 300 or started else spec.problem(status, data)
        self.changed()

    def _end(self, note: str) -> None:
        stream, self.stream, self.note = self.stream, None, note
        if stream:
            stream.cancel()

    def do_try_stop(self) -> None:
        self._end("Stopped.")
        self.changed()

    def stop(self) -> None:
        if self.stream:
            self._end("Stopped.")
