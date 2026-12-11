"""What setup's own steps show and do: the model, this computer, the tabs, and the first question.

Each is a part of SetupModel (model.py) with `blocks()` and, where it reads something,
`load()` and `leave()`. None of them can stop a person from going on.
"""
from __future__ import annotations

import os
import re
import shutil
from typing import Any, Callable

from harbor_shell.client import TurnState
from harbor_shell.pages.settings import spec
from harbor_shell.pages.settings.general import EXTRA_TABS, MOST_TABS, TABS_KEY, chosen_tabs

PRIVACY = "https://github.com/adjad/Harbor/blob/main/PRIVACY.md"
WORDS_PER_TOKEN = 0.75                  # English text, the usual rule of thumb
POLL, SLOW_POLL, OFFLINE_POLL = 2, 3, 30
SLOW_START = 30                         # unanswered polls before setup says Harbor is slow: a minute
MOST_TRIES = 20                         # polls for a finished download to become the model: a minute


class Outbox:
    """Saves, sent one at a time and in order, because the service reads, changes and writes
    one file. What the service didn't answer waits for the next `flush`. A newer save with the
    same key takes an older one's place."""

    def __init__(self, ctx: Any, changed: Callable[[], None]):
        self.ctx, self._changed = ctx, changed
        self._jobs: list[tuple] = []
        self._sending = False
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

    def flush(self) -> None:
        if self._sending or not self._jobs:
            return
        self._sending = True
        job = self._jobs.pop(0)
        key, method, path, body, done = job

        def answer(status: int, data: Any) -> None:
            self._sending = False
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

def plain_label(label: Any) -> str:
    """"Gemma 4 E4B · 4-bit" reads "Gemma 4 E4B"."""
    return str(label or "").split(" · ")[0].strip() or "the model"


def plain_reason(text: Any, otherwise: str) -> str:
    """The service's sentence, unless it speaks of another system."""
    text = str(text or "").strip()
    return otherwise if not text or re.search(r"\b(macs?|macos|omlx|terminal)\b", text, re.I) else text


def answers(model: Any) -> bool:
    """Whether a download is a model that can answer. Search has its own."""
    return bool(model) and not re.search(r"embedding|rerank", str(model), re.I)


def time_left(seconds: float) -> str:
    if seconds < 60:
        return "less than a minute left"
    minutes = round(seconds / 60)
    if minutes < 60:
        return "about a minute left" if minutes == 1 else f"about {minutes} minutes left"
    return f"about {minutes / 60:.1f} hours left"


def space_needed(size_gb: float) -> int:
    """The model, and room to work while it arrives."""
    return int(-(-size_gb * 1.45 // 1))


class Brain(spec.Model):
    """The model that answers: what this computer can run, its download, and switching to it.

    `phase()` is the one word everything here is drawn from:
    starting | ready | get | asking | downloading | offline | finishing | stopped | failed | stuck | none
    """

    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.status: dict[str, Any] | None = None
        self.tasks: list[dict] = []
        self.chosen = ""                        # what the person picked: local | cloud
        self.model_id = ""                      # the download being followed
        self.free_gb: float | None = None
        self.busy = ""                          # download | stop | apply: a press being sent
        self.failure = ""                       # why a press didn't work
        self.trouble = ""                       # why a finished download isn't the model yet
        self.offline = False
        self._offline_at = 0
        self._silent = 0                        # polls in a row with no answer
        self._tries = 0
        self._applied = ""                      # switched to already; only waiting for it to start
        self._tested = False
        self._read = 0
        self._shown = False
        self._timer: Callable[[], None] | None = None

    # --- reading ----------------------------------------------------------------------------

    def load(self) -> None:
        self._shown = True
        self.refresh()

    def leave(self) -> None:
        self._shown = False
        self._read += 1                         # an answer on its way starts no new poll
        self._cancel()

    def _cancel(self) -> None:
        if self._timer:
            self._timer()
            self._timer = None

    def _later(self, seconds: float, work: Callable[[], None]) -> None:
        self._cancel()
        if not self._shown:
            return

        def due() -> None:
            self._timer = None
            work()
        self._timer = self.ctx.after(seconds, due)

    def refresh(self) -> None:
        if self.busy:
            return                              # its answer reads what is needed next
        self._cancel()
        self._read += 1
        turn = self._read

        def answer(status: int, data: Any) -> None:
            if turn != self._read or self.busy:
                return
            if 200 <= status < 300 and isinstance(data, dict):
                self._got_status(data)
            else:
                self._silent += 1
                self._later(POLL, self.refresh)
            self.changed()
        self.ctx.api.get("/setup/status", None, answer)

    def _got_status(self, data: dict) -> None:
        self.status, self._silent = data, 0
        self.free_gb = self._free_gb()
        if self.ready:
            self.offline, self.trouble, self.failure, self._tries = False, "", "", 0
            if self._testing():
                self._later(POLL, self.refresh)
            return
        if self._device().get("state") == "untested" and not self._tested:
            self._tested = True
            self.ctx.api.post("/setup/self-test", {}, lambda _status, _data: self.refresh())
        self._read_downloads()

    def _read_downloads(self) -> None:
        self._read += 1
        turn = self._read

        def answer(status: int, data: Any) -> None:
            if turn != self._read or self.busy:
                return
            if 200 <= status < 300:
                self._got_tasks(data)
            self._go_on()
            self.changed()
        self.ctx.api.get("/engine/downloads", None, answer)

    def _got_tasks(self, data: Any) -> None:
        rows = data.get("tasks") if isinstance(data, dict) else None
        self.tasks = [row for row in rows or [] if isinstance(row, dict) and answers(row.get("model"))]
        moving = next((t for t in self.tasks if t.get("state") in ("pending", "downloading")), None)
        if moving:
            self.model_id = moving["model"]
        task = self._task()
        arrived = task.get("downloaded_bytes") or 0
        if task.get("state") == "failed" and task.get("reason") == "offline":
            if not self.offline:
                self.offline, self._offline_at = True, arrived
        elif task and (task["state"] not in ("pending", "downloading") or arrived > self._offline_at):
            self.offline = False                # it moves again, or ended another way

    def _go_on(self) -> None:
        """Whatever happens next by itself."""
        phase = self.phase()
        if self._task().get("state") in ("pending", "downloading"):
            self._later(POLL, self._read_downloads)
        elif phase == "offline":
            self._later(OFFLINE_POLL, lambda: self._download(self._model()))
        elif phase == "finishing":
            self._finish()
        elif self._testing():
            self._later(POLL, self.refresh)

    def _finish(self) -> None:
        if self._tries >= MOST_TRIES:
            self.trouble = "The download finished, but the model didn't start."
        elif self._model() in self._installed() and self._applied != self._model():
            self._apply()
        else:
            self._tries += 1
            self._later(SLOW_POLL, self.refresh)

    def _apply(self) -> None:
        body: dict[str, Any] = {"model": self._model()}
        if token := self.status.get("configuration_token"):
            # Refused if the person chose another model meanwhile.
            body.update(automatic=True, expected_configuration=token)
        self.busy = "apply"

        def answer(status: int, data: Any) -> None:
            self.busy = ""
            if 200 <= status < 300 and isinstance(data, dict):
                self._applied = body["model"]
                self._got_status(data)
            else:
                self._tries += 1
                if status == 409 and self._tries > 1:
                    self.trouble = plain_reason(spec.problem(status, data), "Harbor couldn't use that model.")
                else:
                    self._later(SLOW_POLL, self.refresh)
            self.changed()
        self.ctx.api.post("/setup/apply", body, answer)

    # --- what is known ----------------------------------------------------------------------

    def _models(self) -> dict:
        return (self.status or {}).get("models") or {}

    def _device(self) -> dict:
        device = (self.status or {}).get("device")
        return device if isinstance(device, dict) else {}

    def _testing(self) -> bool:
        return self._device().get("state") == "testing"

    def _installed(self) -> dict[str, str]:
        return {row["id"]: row.get("label") or row["id"] for row in self._models().get("installed") or []
                if isinstance(row, dict) and row.get("id")}

    def _offer(self) -> dict:
        return self._models().get("download") or {}

    def _model(self) -> str:
        """The one being fetched, else one already here, else the one to fetch."""
        return self.model_id or self._models().get("use") or self._offer().get("model") or ""

    def _task(self) -> dict:
        return next((task for task in self.tasks if task["model"] == self._model()), {})

    def _size_gb(self) -> float:
        offer = self._offer()
        size = offer.get("size_gb") if offer.get("model") == self._model() else None
        return size if isinstance(size, (int, float)) else (self._task().get("total_bytes") or 0) / 1e9

    def label(self) -> str:
        offer, model = self._offer(), self._model()
        if offer.get("model") == model:
            return plain_label(offer.get("label"))
        return plain_label(self._installed().get(model))

    def _free_gb(self) -> float | None:
        folder = str((self.status.get("omlx") or {}).get("model_dir") or os.path.expanduser("~"))
        while folder and not os.path.isdir(folder) and folder != os.path.dirname(folder):
            folder = os.path.dirname(folder)
        try:
            return shutil.disk_usage(folder).free / 1e9
        except OSError:
            return None

    @property
    def ready(self) -> bool:
        return bool(self.status) and bool(self.status.get("ready") or self.status.get("remote_only"))

    def phase(self) -> str:
        if self.status is None:
            return "starting"
        if self.ready:
            return "ready"
        if self.trouble:
            return "stuck"
        if self.offline:
            return "offline"
        if self.busy == "download":
            return "asking"
        state = self._task().get("state")
        if state in ("pending", "downloading"):
            return "downloading"
        if self._model() in self._installed() or state == "completed":
            return "finishing"
        if self.failure or state == "failed":
            return "failed"
        if state == "cancelled":
            return "stopped"
        return "get" if self._model() else "none"

    def choice(self) -> str:
        """local | cloud, or "" while the test that decides it is running."""
        if self.chosen:
            return self.chosen
        phase = self.phase()
        if phase == "none":
            return "cloud"
        if phase != "get":
            return "local"                      # already under way
        if self._testing():
            return ""
        return "cloud" if self._device().get("recommend") == "cloud" else "local"

    # --- what it shows ----------------------------------------------------------------------

    def device_row(self) -> tuple:
        device = self._device()
        state, name = device.get("state"), str(device.get("name") or "This computer")
        if self._testing():
            return (spec.Row("Testing this computer", "You can go on while it runs.",
                             controls=(spec.Spinner("Testing"),), key="device"),)
        speed = device.get("tokens_per_second")
        if state in ("ok", "slow") and isinstance(speed, (int, float)) and speed > 0:
            words = max(1, round(speed * WORDS_PER_TOKEN))
            title = f"{name}, about {words} {'word' if words == 1 else 'words'} a second"
            explain = device.get("recommend") == "cloud" or state == "slow"
            why = plain_reason(device.get("why"), "") if explain else ""
            return (spec.Row(title, why, key="device"),)
        if state == "failed":
            return (spec.Row("The speed test didn't finish", plain_reason(device.get("detail"), ""), key="device",
                             controls=(spec.Button("Test again", ("brain_test",)),)),)
        hardware = (self.status or {}).get("hardware") or {}
        if not hardware.get("chip"):
            return ()
        memory = f", {hardware['ram_gb']} GB of memory" if hardware.get("ram_gb") else ""
        return (spec.Row(f"{hardware['chip']}{memory}", key="device"),)

    def local_rows(self) -> tuple:
        return getattr(self, f"_show_{self.phase()}")()

    def _row(self, title: str, detail: str = "", *controls: Any, tone: str = "plain") -> spec.Row:
        return spec.Row(title, detail, tone, tuple(c for c in controls if c), key="model")

    def _show_starting(self) -> tuple:
        if self._silent < SLOW_START:
            return (self._row("Starting Harbor…", "This can take a minute the first time.",
                              spec.Spinner("Starting")),)
        return (self._row("Harbor is slow to start", self.failure or "Start it again, or keep waiting.",
                          spec.Button("Start again", ("brain_restart",), "primary")),)

    def _show_ready(self) -> tuple:
        remote = self.status.get("remote_model") or {}
        if self.status.get("remote_only"):
            where = remote.get("provider") or "your cloud provider"
            return (self._row("Harbor is ready to answer", f"It answers through {where}."),)
        used = next((r.get("model") for r in self.status.get("roles") or [] if r.get("endpoint") == "local"), "")
        label = plain_label(self._installed().get(used))
        return (self._row("Harbor is ready to answer", f"It uses {label}, on this computer."),)

    def _get_button(self, label: str, style: str = "primary") -> spec.Button:
        return spec.Button(label, ("brain_get",), style)

    def _offer_detail(self) -> str:
        size = self._size_gb()
        once = f"{size:.1f} GB, downloaded once. " if size else ""
        return once + "It runs here, so your mail and files stay here."

    def _show_get(self) -> tuple:
        row = self._row(f"Download {self.label()}", self._offer_detail(), self._get_button("Download"))
        return (row, *self._space())

    def _space(self) -> tuple:
        size = self._size_gb()
        if not size or self.free_gb is None or self.free_gb >= space_needed(size):
            return ()
        return (spec.Note(f"This computer has {self.free_gb:.1f} GB free. The download needs about "
                          f"{space_needed(size)} GB. Free some space first.", "warn"),)

    def _show_asking(self) -> tuple:
        return (self._row(f"Download {self.label()}", self._offer_detail(),
                          spec.Spinner("Starting the download")),)

    def _fraction(self) -> float | None:
        task, total = self._task(), self._size_gb() * 1e9
        total = task.get("total_bytes") or total
        if total:
            return min(1.0, (task.get("downloaded_bytes") or 0) / total)
        return None

    def _show_downloading(self) -> tuple:
        task = self._task()
        total, done = task.get("total_bytes") or self._size_gb() * 1e9, task.get("downloaded_bytes") or 0
        detail = [f"{done / 1e9:.1f} of {total / 1e9:.1f} GB"] if total else []
        speed = task.get("bytes_per_second") or 0
        if speed > 0 and total > done:
            detail.append(time_left((total - done) / speed))
        return (self._row(f"Downloading {self.label()}", ", ".join(detail), spec.Progress(self._fraction()),
                          spec.Button("Stop", ("brain_stop",), enabled=self.busy != "stop")),)

    def _show_offline(self) -> tuple:
        return (self._row("Waiting for the internet",
                          "Harbor needs this download, or a cloud provider, to answer. "
                          "It goes on by itself when you're back online.",
                          None if self.busy else self._get_button("Try now", "pill"), tone="warn"),)

    def _show_finishing(self) -> tuple:
        return (self._row(f"Getting {self.label()} ready", "This takes a moment.", spec.Spinner("Getting ready")),)

    def _show_stopped(self) -> tuple:
        return (self._row("You stopped the download", "It goes on from where it was.",
                          self._get_button("Resume")),)

    def _show_failed(self) -> tuple:
        why = self.failure or plain_reason(self._task().get("message"), "Something went wrong on the way.")
        return (self._row("The download stopped", why, self._get_button("Try again"), tone="warn"), *self._space())

    def _show_stuck(self) -> tuple:
        return (self._row("The model isn't ready", self.trouble,
                          spec.Button("Try again", ("brain_retry",), "primary"),
                          self._get_button("Download again", "pill"), tone="warn"),)

    def _show_none(self) -> tuple:
        return (self._row("No model fits this computer", "A cloud provider can answer instead."),)

    def line(self) -> Any:
        """How the model is doing, in one quiet line under the later steps."""
        phase, label = self.phase(), self.label()
        if phase == "downloading":
            fraction = self._fraction()
            return spec.Progress(fraction, f"Downloading {label}"
                                 + (f", {int(fraction * 100)}%" if fraction is not None else ""))
        says = {"starting": "Starting Harbor…", "ready": "Harbor is ready to answer.",
                "asking": f"Starting the {label} download…", "finishing": f"Getting {label} ready…",
                "offline": "The download is waiting for the internet."}.get(phase)
        if says:
            return spec.Text(says, "footnote", "muted")
        says = {"stopped": "The download is stopped.", "failed": "The download stopped.",
                "stuck": "The model isn't ready."}.get(phase, "Harbor can't answer yet.")
        return spec.Controls((spec.Text(says, "footnote", "warn"),
                              spec.Button("Choose a model" if phase in ("get", "none") else "See why",
                                          ("step_open", "model"), "link")))

    # --- presses ----------------------------------------------------------------------------

    def choose(self, where: str) -> None:
        self.chosen = where
        self.changed()

    def do_brain_test(self) -> None:
        self.status = {**self.status, "device": {**self._device(), "state": "testing"}}
        self.ctx.api.post("/setup/self-test", {}, lambda _status, _data: self.refresh())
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
        self._tries, self._applied, self.trouble, self.failure = 0, "", "", ""
        self._download(self._model())

    def do_brain_retry(self) -> None:
        self._tries, self._applied, self.trouble = 0, "", ""
        self.refresh()
        self.changed()

    def _download(self, model: str) -> None:
        if self.busy or not model:
            return
        self._send("download", "/engine/downloads", model)

    def do_brain_stop(self) -> None:
        if not self.busy:
            self._send("stop", "/engine/downloads/cancel", self._model())

    def _send(self, what: str, path: str, model: str) -> None:
        self._cancel()
        self._read += 1                         # a look that set out before this press is out of date
        self.busy, self.model_id = what, model

        def answer(status: int, data: Any) -> None:
            self.busy = ""
            if 200 <= status < 300:
                self._got_tasks(data)
            elif not self.offline:
                self.failure = plain_reason(spec.problem(status, data), "That didn't work. Try again.")
            if what == "stop":
                self.failure = ""
            self._go_on()
            self.changed()
        self.ctx.api.post(path, {"model": model}, answer)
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
