"""Connecting accounts: mail, calendar, a notes folder, a phone, the browser, and the chat apps.

The service lists every kind of account with what to ask for (service/setup/connections.py), so
nothing here knows a provider by name. First-run setup uses the same part.

IMPORTANT rules:
- A password or token is read with `take` as it is sent: afterwards it is in no draft, no
  state and no message. The box it was typed in is emptied by raising `reset`.
- A Google sign-in address pasted by hand holds Google's one-time code. It is read with `take`
  as it is sent and dropped whenever the wait ends or the page is hidden. What comes back is
  shown only as one of PASTE_SAYS, never in the service's words, which could quote it.
- A QR code can hold a secret that is shown once. It is drawn, never logged, and dropped when
  the page is hidden.
"""
from __future__ import annotations

import time
from typing import Any, Callable
from urllib.parse import quote

from . import spec

clock = time.monotonic
BROWSER_WAIT = 600                  # seconds Harbor waits for a sign-in in the browser
TICK = 1.5
SHARED = ("drafts", "open", "_asking")


class Nest:
    """For a part with parts of its own. The page hands its drafts to the parts it adopts, and
    without this the inner ones would go on reading the old drafts."""

    def __setattr__(self, name: str, value: Any) -> None:
        super().__setattr__(name, value)
        if name in SHARED:
            for part in self.__dict__.get("parts", ()):
                setattr(part, name, value)


class Part(Nest, spec.Model):
    """A block of a page that loads itself, polls only while shown, and drops answers that a
    newer change has outrun."""

    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.here = False
        self.refusal = 0                        # status of the last change that was refused
        self.turn = 0                           # raised as a change is sent and as it is answered
        self._timer: Callable[[], None] | None = None

    def blocks(self) -> tuple:
        raise NotImplementedError

    def view(self) -> spec.View:
        return spec.View(self.blocks())

    def load(self) -> None:
        self.here = True
        for part in self.parts:
            part.load()

    def leave(self) -> None:
        self.here = False
        self.rest()
        for part in self.parts:
            part.leave()

    def schedule(self) -> None:
        """Ask for the next look with `later`, when something is in progress."""

    def look(self) -> None:
        """What a timer runs."""

    def later(self, seconds: float = TICK) -> None:
        if self.here and self._timer is None:
            self._timer = self.ctx.after(seconds, self._due)

    def rest(self) -> None:
        if self._timer is not None:
            self._timer()
            self._timer = None

    def _due(self) -> None:
        self._timer = None
        if self.here:
            self.look()

    def read(self, path: str, done: Callable[[dict], None], failed: Callable[[str, int], None]) -> None:
        turn = self.turn

        def answer(status: int, data: Any) -> None:
            if turn == self.turn:
                if 200 <= status < 300 and isinstance(data, dict):
                    done(data)
                else:
                    failed(spec.problem(status, data), status)
            self.schedule()
            self.changed()
        self.ctx.api.get(path, None, answer)

    def change(self, method: str, path: str, body: dict | None, done: Callable[[dict], None] | None = None,
               failed: Callable[[str], None] | None = None) -> None:
        self.turn += 1

        def answer(status: int, data: Any) -> None:
            self.turn += 1
            if 200 <= status < 300:
                if done:
                    done(data if isinstance(data, dict) else {})
            elif failed:
                self.refusal = status
                failed(spec.problem(status, data))
            self.schedule()
            self.changed()
        getattr(self.ctx.api, method)(path, body, answer)


def button(label: str, *action: Any, **how: Any) -> spec.Button:
    return spec.Button(label, action, **how)


def confirm(title: str, message: str, yes: str, *action: Any, danger: bool = True) -> spec.Confirm:
    return spec.Confirm(title, message, button(yes, *action, style="danger" if danger else "primary"),
                        button("Cancel", "never_mind"))


GOOGLE = "google"                   # the kind mail registers for Google accounts
GOOGLE_STATUS = "/assistant/gmail/status"
PASTE = "account_paste"             # the draft of a Google sign-in address pasted by hand
PASTED = "/providers/mail/google/pasted"
PASTE_SAYS = {
    400: "That isn't the address from this sign-in. Paste the address the browser shows after you sign in.",
    403: "Only Harbor's own window can change this.",
    409: "This sign-in is over. Connect again to start a new one.",
    502: "Google didn't connect this account. Try connecting again.",
}
PASTE_OTHER = "That didn't work. Try again."
PASTE_HOW = ("If the browser can't open Harbor's page after you sign in, copy the whole address from its "
             "address bar and paste it here.")
ELSEWHERE_CHECKING = "Harbor is checking whether this also signs it out on your other computers."
ELSEWHERE_UNKNOWN = "Harbor couldn't check whether this also signs it out of Google on your other computers."


class Elsewhere:
    """Whether removing a Google account, or resetting, also signs Harbor out of Google on the
    person's other computers. Google keeps one permission for all of them. The service's own
    sentences are shown word for word, read afresh each time the question is asked."""

    def __init__(self, ctx: Any, changed: Callable[[], None]):
        self.ctx, self.changed = ctx, changed
        self.asked = ""                     # the question this answer belongs to
        self.answer: dict | None = None     # None: still checking; {}: couldn't check
        self.turn = 0

    def forget(self) -> None:
        self.asked, self.answer = "", None
        self.turn += 1

    def still(self, asking: str) -> None:
        """A question that was closed is read again when it is asked again."""
        if self.asked and asking != self.asked:
            self.forget()

    def check(self, question: str) -> None:
        """Reads it once for each time `question` is asked."""
        if question == self.asked:
            return
        self.asked, self.answer = question, None
        self.turn += 1
        turn = self.turn

        def answer(status: int, data: Any) -> None:
            if turn != self.turn:
                return
            if 200 <= status < 300 and isinstance(data, dict):
                self.answer = {"ok": True, **data}
            else:                           # 404: this service has no Google accounts to sign out of
                self.answer = {"ok": True} if status == 404 else {}
            self.changed()
        self.ctx.api.get(GOOGLE_STATUS, None, answer)

    def _note(self, pick: Callable[[dict], Any]) -> tuple[str, bool]:
        """(the sentence to add, whether the person may answer yet)."""
        if self.answer is None:
            return ELSEWHERE_CHECKING, False
        if not self.answer.get("ok"):
            return ELSEWHERE_UNKNOWN, True
        note = pick(self.answer)
        return (note.strip() if isinstance(note, str) else ""), True

    def for_account(self, email: str) -> tuple[str, bool]:
        def pick(data: dict) -> Any:
            rows = [row for row in data.get("accounts") or () if isinstance(row, dict)]
            return next((row.get("disconnect_note") for row in rows
                         if str(row.get("email") or "").lower() == email.lower()), "")
        return self._note(pick)

    def for_reset(self) -> tuple[str, bool]:
        return self._note(lambda data: data.get("reset_note"))

    def ask(self, title: str, message: str, yes: str, *action: Any, note: tuple[str, bool]) -> spec.Confirm:
        line, ready = note
        return spec.Confirm(title, f"{message} {line}".strip() if line else message,
                            button(yes, *action, style="danger", enabled=ready), button("Cancel", "never_mind"))


def waiting(words: str) -> spec.Card:
    return spec.Card((spec.Controls((spec.Spinner(words),)),))


def unreachable(title: str, why: str, *again: Any) -> spec.Card:
    return spec.Card((spec.Row(title, why, "bad", (button("Try again", *again),)),))


def in_path(text: str) -> str:
    return quote(text, safe="@:")


def countdown(seconds: float) -> str:
    left = max(0, int(seconds + 0.999))
    return f"{left // 60}:{left % 60:02d}"


class KeyringPart(Part):
    """Where passwords are kept: the desktop's keyring, or Harbor's own locked file where there is none.

    Two parts of one page can each have one, so its verbs and drafts start with the owner's name."""

    def __init__(self, ctx: Any, owner: str):
        super().__init__(ctx)
        self.owner = owner
        self.state: dict | None = None              # {"backend", "state", "detail"[, "leaves"]}
        self.leaving = False                        # the person asked to go on without their old keyring
        self.busy, self.problem, self.resets = False, "", 0
        self.opened: Callable[[], None] = lambda: None      # the owner's follow-up once it is ready
        self.boxes = (f"{owner}_passphrase", f"{owner}_passphrase_again")
        setattr(self, f"do_{owner}_unlock", self.unlock)
        setattr(self, f"do_{owner}_make_file", self._make_file)
        setattr(self, f"do_{owner}_keyring_check", self._check)
        setattr(self, f"do_{owner}_leave_keyring", self._leave_keyring)

    def load(self) -> None:
        super().load()
        self.look()

    def leave(self) -> None:
        super().leave()
        self.leaving = False
        self._take_boxes()

    def look(self) -> None:
        self.leaving = False                        # whatever is found, the person is asked again
        self.read("/linux/secrets", self.known, lambda _why, _status: None)

    def known(self, data: dict) -> None:
        if "state" in data:
            self.state = data
            self.leaving = self.leaving and self.leaves

    @property
    def leaves(self) -> bool:
        """Harbor kept passwords in a keyring that isn't there now; its own file would hide them."""
        return bool(self.state) and self.state["state"] == "setup" and bool(self.state.get("leaves"))

    @property
    def ready(self) -> bool:
        return bool(self.state) and self.state["state"] == "ready"

    def refused(self, status: int, why: str) -> bool:
        """A password could not be saved. True when the reason is the store: its card says what to do."""
        if status not in (409, 423):
            return False
        if status == 423:
            self.state = {"backend": (self.state or {}).get("backend", "keyring"), "state": "locked", "detail": why}
        self.look()
        return True

    @property
    def in_file(self) -> bool:
        return bool(self.state) and self.state["backend"] == "file"

    def _take_boxes(self) -> tuple[str, str]:
        first, again = (self.take(box) for box in self.boxes)
        self.resets += 1
        return first, again

    def _send(self, path: str, body: dict) -> None:
        self.busy, self.problem = True, ""

        def done(data: dict) -> None:
            self.busy = False
            self.known(data)
            if self.ready:
                self.opened()

        def failed(why: str) -> None:
            self.busy, self.problem = False, why
            if path.endswith("/file"):
                self.look()                         # the keyring may be back, or be one to warn about
        self.change("post", path, body, done, failed)
        self.changed()

    def unlock(self) -> None:
        if self.busy:
            return
        if not self.in_file:
            return self._send("/linux/secrets/unlock", {})      # the desktop asks in its own window
        passphrase, _ = self._take_boxes()
        if passphrase:
            return self._send("/linux/secrets/unlock", {"passphrase": passphrase})
        self.problem = "Type your passphrase first."
        self.changed()

    def _leave_keyring(self) -> None:
        self.leaving, self.problem = self.leaves, ""
        self.changed()

    def _make_file(self) -> None:
        first, again = self._take_boxes()
        if self.busy or (self.leaves and not self.leaving):
            return
        if first and first == again:
            agreed = {"leave_keyring": True} if self.leaves else {}
            return self._send("/linux/secrets/file", {"passphrase": first, **agreed})
        self.problem = "Those don't match. Type the same passphrase twice." if first else "Choose a passphrase."
        self.changed()

    def _check(self) -> None:
        self.problem = ""
        self._take_boxes()
        self.look()
        self.changed()

    def blocks(self) -> tuple:
        """Nothing at all while passwords can be saved."""
        if self.state is None or self.ready:
            return ()
        state, detail = self.state["state"], self.state["detail"]
        if state == "locked":
            rows = [spec.Row("Your saved passwords are locked", detail, "warn"), *self.unlock_rows()]
        elif self.leaves:
            rows = self._leaving_rows(detail)
        elif state == "setup":
            rows = [spec.Row("Choose a passphrase", detail or "Harbor keeps your passwords in a locked file."),
                    self._box(0, "Passphrase", "make_file"), self._box(1, "The same passphrase again", "make_file"),
                    spec.Note("Harbor can't recover it. If you forget it, you connect your accounts again."),
                    *self._send_rows("Save passphrase", "make_file")]
        else:
            rows = [spec.Row("Harbor can't keep passwords on this computer", detail, "bad",
                             (button("Check again", f"{self.owner}_keyring_check"),))]
        return (spec.Card(tuple(rows), key=f"{self.owner}-keyring"),)

    def _leaving_rows(self, detail: str) -> list[Any]:
        """Staying with the keyring is the default: the boxes are there only once the person asks."""
        check = f"{self.owner}_keyring_check"
        rows: list[Any] = [spec.Row("Your keyring isn't there", detail, "warn")]
        if not self.leaving:
            problem = [spec.Note(self.problem, "bad")] if self.problem and self.problem != detail else []
            return [*rows, *problem, spec.Controls((
                button("Check again", check, style="primary"),
                button("Use a passphrase instead", f"{self.owner}_leave_keyring")))]
        # No Enter here: only pressing the button that says it leaves the keyring.
        rows += [self._box(0, "Passphrase"), self._box(1, "The same passphrase again"),
                 spec.Note("Harbor can't recover it. If you forget it, you connect your accounts again."),
                 *self._send_rows("Leave the keyring", "make_file",
                                  after=() if self.busy else (button("Cancel", check),))]
        return rows

    def unlock_rows(self) -> list[Any]:
        field = (spec.Field(self.boxes[0], "Passphrase", "Passphrase", secret=True, submit=(f"{self.owner}_unlock",),
                            reset=self.resets, wide=True),) if self.in_file else ()
        return self._send_rows("Unlock", "unlock", *field)

    def _send_rows(self, label: str, verb: str, *field: spec.Field, after: tuple = ()) -> list[Any]:
        control = spec.Spinner("Waiting for the password store…") if self.busy \
            else button(label, f"{self.owner}_{verb}", style="primary")
        return [spec.Controls((*field, control, *after)), *([spec.Note(self.problem, "bad")] if self.problem else [])]

    def _box(self, which: int, label: str, verb: str = "") -> spec.Field:
        return spec.Field(self.boxes[which], label, secret=True, submit=(f"{self.owner}_{verb}",) if verb else None,
                          reset=self.resets, wide=True, show_label=True)


class CalendarChoice(Part):
    """One setting that names a calendar. Left out when the service doesn't have it, or when
    there is nothing to choose between. "" is the choice of none."""

    def __init__(self, ctx: Any, key: str, title: str, path: str, calendars: int):
        super().__init__(ctx)
        self.key, self.title, self.path = key, title, path
        self.calendars = calendars                  # how many it takes for there to be a choice
        self.held: dict | None = None               # the last answer: {"value", "choices"}
        self.saving: str | None = None
        self.problem = ""

    def load(self) -> None:
        super().load()
        self.look()

    def look(self) -> None:
        self.read(self.path, self._known, self._missing)

    def _known(self, data: dict) -> None:
        self.held = data if isinstance(data.get("choices"), list) else None

    def _missing(self, _why: str, status: int) -> None:
        if status == 404:
            self.held = None

    def choose(self, value: str) -> None:
        if self.saving is not None or not self.held or value == self.held["value"]:
            return
        self.saving, self.problem = value, ""

        def done(data: dict) -> None:
            self.saving = None
            self._known(data)

        def failed(why: str) -> None:
            self.saving = None
            self.problem = f"That wasn't saved, so the earlier choice is back. {why}"
        self.change("put", self.path, {"value": value}, done, failed)
        self.changed()

    def blocks(self) -> tuple:
        """Rows for the card that holds it."""
        choices = self.held["choices"] if self.held else []
        if sum(1 for choice in choices if choice["value"]) < self.calendars:
            return ()
        chosen = self.held["value"] if self.saving is None else self.saving
        detail = next((c.get("detail") or "" for c in choices if c["value"] == chosen), "")
        row = spec.Row(self.title, detail, key=self.key, controls=(
            spec.Dropdown(self.title, tuple((c["value"], c["label"]) for c in choices), chosen,
                          ("account_target", self.key), self.saving is None),))
        return (row, *([spec.Note(self.problem, "bad")] if self.problem else []))


class EventTargetPart(Part):
    """Which connected calendar Harbor writes to."""

    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.adopt(CalendarChoice(ctx, "events", "New events go to", "/linux/calendar/target", 2))
        self.adopt(CalendarChoice(ctx, "day", "Write my Day plan to", "/linux/calendar/day", 1))

    def look(self) -> None:
        for part in self.parts:
            part.look()

    def do_account_target(self, key: str, value: str) -> None:
        next(part for part in self.parts if part.key == key).choose(value)

    def blocks(self) -> tuple:
        rows = tuple(row for part in self.parts for row in part.blocks())
        return (spec.Card(rows, key="event-target"),) if rows else ()


STATE_TONE = {"ok": "muted", "working": "muted", "reconnect": "warn", "error": "bad", "locked": "warn"}
STATE_WORDS = {"ok": "Connected", "working": "Getting ready…", "reconnect": "Sign in again to keep using it.",
               "error": "Something is wrong with this account. Reconnect it.",
               "locked": "Your saved passwords are locked. Unlock them to go on."}
REMOVED = {"folder": "Harbor stops reading this folder. Your files stay where they are.",
           "pair": "Harbor forgets this connection. You can pair it again later."}
REMOVED_ACCOUNT = ("Harbor stops using this account and forgets how to sign in to it. "
                   "The account itself isn't changed.")


class AccountsPart(Part):
    def __init__(self, ctx: Any, apps: bool = True):
        super().__init__(ctx)
        self.kinds: list[dict] | None = None
        self.offline = ""
        self.form: tuple[str, str] | None = None        # (kind, the account to reconnect or "")
        self.sending = ""                               # the kind being connected
        self.wait: dict[str, Any] | None = None         # a sign-in or pairing in progress
        self.problems: dict[str, str] = {}              # by kind
        self.saving: dict[tuple[str, str, str], Any] = {}   # options on their way
        self.removing: tuple[str, str] | None = None
        self.unlocking = ""                             # the locked account whose passphrase is being typed
        self.store_needed = False                       # a connection failed because of the password store
        self.resets = 0
        self.pasting, self.paste_problem = False, ""    # a Google address pasted by hand
        self.listed: Callable[[], None] = lambda: None  # told when an account comes or goes
        self.keyring = self.adopt(KeyringPart(ctx, "account_store"))
        self.keyring.opened = self._unlocked
        self.target = self.adopt(EventTargetPart(ctx))
        self.apps = self.adopt(ChatAppsPart(ctx)) if apps else None
        self.google = Elsewhere(ctx, self.changed)

    # --- loading

    def load(self) -> None:
        super().load()
        self.look()

    def leave(self) -> None:
        super().leave()
        if self.wait and self.wait["state"] == "pair" and self.wait["qr"]:
            self.wait = None
        self.ctx.release("pairing")
        self._forget_paste()
        for kind in self.kinds or ():
            self._forget_passwords(kind)

    def look(self) -> None:
        self._run_out()
        self.read("/setup/accounts", self._listed, self._unlisted)

    def _unlisted(self, why: str, _status: int) -> None:
        self.offline = why

    def _listed(self, data: dict) -> None:
        self.offline = ""
        if isinstance(data.get("kinds"), list):
            before, self.kinds = self._ids(), data["kinds"]
            self._check_wait()
            if before is not None and before != self._ids():
                self.target.look()
                self.listed()

    def _ids(self) -> set[tuple[str, str]] | None:
        return None if self.kinds is None else {(k["id"], a["id"]) for k in self.kinds for a in k["accounts"]}

    def _unlocked(self) -> None:
        self.unlocking, self.store_needed = "", False
        self.problems.clear()
        self.look()
        self.target.look()

    def do_account_unlock(self, key: str) -> None:
        """The desktop's keyring asks in its own window; Harbor's file needs a passphrase typed here."""
        self.unlocking, self.keyring.problem, self.store_needed = key, "", False
        if not self.keyring.in_file:
            self.keyring.unlock()
        self.changed()

    def schedule(self) -> None:
        working = any(a["state"] == "working" for kind in self.kinds or () for a in kind["accounts"])
        if working or (self.wait and not self.wait["over"]):
            self.later(1 if self.wait and self.wait["until"] else TICK)

    def do_account_check(self) -> None:
        self.offline = ""
        self.look()
        self.changed()

    # --- connecting

    def _kind(self, kind_id: str) -> dict:
        return next(k for k in self.kinds or () if k["id"] == kind_id)

    def _field(self, kind: dict, field: dict) -> str:
        return f"account_field:{kind['id']}:{field['id']}"

    def _forget_passwords(self, kind: dict) -> None:
        for field in kind["fields"]:
            if field["kind"] == "password" and self.take(self._field(kind, field)):
                self.resets += 1

    def do_account_connect(self, kind_id: str, account: str = "") -> None:
        kind = self._kind(kind_id)
        self.problems.pop(kind_id, None)
        self.asking, self.wait = "", None
        self.ctx.release("pairing")
        self._start_drafts(kind, account)
        if [f["kind"] for f in kind["fields"]] == ["path"]:
            self._pick_folder(kind, kind["fields"][0], lambda: self._send(kind, account))
        elif kind["fields"]:
            self.form = (kind_id, account)
        else:
            self._send(kind, account)
        self.changed()

    def _start_drafts(self, kind: dict, account: str) -> None:
        label = next((a["label"] for a in kind["accounts"] if a["id"] == account), "")
        for field in kind["fields"]:
            known = label if field["kind"] == "email" and "@" in label else field["default"]
            self.drafts[self._field(kind, field)] = known
        self.resets += 1

    def do_account_cancel(self) -> None:
        if self.form:
            kind = self._kind(self.form[0])
            for field in kind["fields"]:
                self.take(self._field(kind, field))
            self.problems.pop(kind["id"], None)
        self.form = None
        self.changed()

    def do_account_choose(self, kind_id: str, field_id: str, value: str) -> None:
        self.drafts[f"account_field:{kind_id}:{field_id}"] = value
        self.changed()

    def do_account_folder(self, kind_id: str, field_id: str) -> None:
        kind = self._kind(kind_id)
        self._pick_folder(kind, next(f for f in kind["fields"] if f["id"] == field_id), self.changed)

    def _pick_folder(self, kind: dict, field: dict, then: Callable[[], None]) -> None:
        def picked(path: str | None) -> None:
            if path:
                self.drafts[self._field(kind, field)] = path
                then()
        self.ctx.choose_folder("Choose a folder", picked)

    def do_account_send(self, kind_id: str) -> None:
        if self.form and self.form[0] == kind_id and not self.sending:
            self._send(self._kind(kind_id), self.form[1])
            self.changed()

    def _send(self, kind: dict, account: str) -> None:
        for field in kind["fields"]:
            if not field["optional"] and not self.draft(self._field(kind, field)).strip():
                self.problems[kind["id"]] = f"{field['label']} is needed."
                return
        values = {}
        for field in kind["fields"]:
            name = self._field(kind, field)
            secret = field["kind"] == "password"
            values[field["id"]] = self.take(name) if secret else self.draft(name).strip()
            self.resets += secret
        self.problems.pop(kind["id"], None)
        self.sending = kind["id"]
        before = {a["id"]: (a["state"], a["detail"]) for a in kind["accounts"]}
        self.change("post", f"/setup/accounts/{kind['id']}", {"values": values, "account": account or None},
                    lambda data: self._started(kind, account, before, data),
                    lambda why: self._not_started(kind, why))

    def _not_started(self, kind: dict, why: str) -> None:
        self.sending = ""
        self.problems[kind["id"]] = why
        if self.keyring.refused(self.refusal, why):
            self.store_needed, self.unlocking = True, ""

    def _started(self, kind: dict, account: str, before: dict, data: dict) -> None:
        self.sending = ""
        result = data.get("result") or {}
        state = result.get("state")
        if state == "retry":
            self.problems[kind["id"]] = result.get("detail") or "Check the details and try again."
        elif state in ("open", "pair"):
            self._begin_wait(kind, account, before, result)
        elif state == "ok":
            self._close_form(kind)
        self._listed(data)

    def _close_form(self, kind: dict) -> None:
        for field in kind["fields"]:
            self.take(self._field(kind, field))
        self.form = None

    # --- waiting for a sign-in or a pairing

    def _begin_wait(self, kind: dict, account: str, before: dict, result: dict) -> None:
        self._close_form(kind)
        qr = result.get("qr") or ""
        if qr and not self.here:
            return                                      # shown once, and nobody is looking
        seconds = result.get("expires_in")
        self.wait = {"kind": kind["id"], "account": account, "before": before, "state": result["state"],
                     "detail": result.get("detail") or "", "url": result.get("open_url") or "",
                     "code": result.get("code") or "", "qr": qr, "over": False,
                     "until": clock() + seconds if seconds else None, "since": clock()}
        if result["state"] == "open" and self.here:
            self.do_account_page()
        elif qr or self.wait["code"]:
            self.ctx.hold("pairing")

    def do_account_page(self) -> None:
        if self.wait and self.wait["url"].startswith("https://"):
            self.ctx.open_uri(self.wait["url"])

    def do_account_stop(self) -> None:
        self._end_wait()
        self.changed()

    def _end_wait(self, problem: str = "") -> None:
        if self.wait and problem:
            self.problems[self.wait["kind"]] = problem
        self.wait = None
        self.ctx.release("pairing")
        self._forget_paste()

    # --- a Google sign-in address pasted by hand, when the browser couldn't reach Harbor

    def _forget_paste(self) -> None:
        if self.take(PASTE):
            self.resets += 1
        self.paste_problem = ""

    def do_account_paste(self) -> None:
        address = self.take(PASTE).strip()
        self.resets += 1
        wait = self.wait
        if self.pasting or not wait or wait["kind"] != GOOGLE or wait["state"] != "open":
            return self.changed()
        if not address:
            self.paste_problem = "Paste the address first."
            return self.changed()
        self.pasting, self.paste_problem = True, ""

        def done(_data: dict) -> None:
            self.pasting = False
            self._end_wait()
            self.look()

        def failed(_why: str) -> None:
            self.pasting = False
            status = self.refusal
            why = spec.OFFLINE if status in (0, 503, 504) else PASTE_SAYS.get(status, PASTE_OTHER)
            if status in (409, 502):                    # the sign-in is over: Connect starts it again
                self._end_wait(why)
            else:                                       # 400: not this sign-in's address; it still waits
                self.paste_problem = why
        self.change("post", PASTED, {"url": address}, done, failed)
        self.changed()

    def _run_out(self) -> None:
        wait = self.wait
        if not wait or wait["over"]:
            return
        if wait["until"] is not None and clock() >= wait["until"]:
            wait.update(over=True, qr="", code="")
            self.ctx.release("pairing")
            self.changed()
        elif clock() - wait["since"] > BROWSER_WAIT:
            self._end_wait("Harbor stopped waiting. Connect again when you're ready.")
            self.changed()

    def _check_wait(self) -> None:
        """Done when an account is new or has changed since the wait began."""
        if not self.wait:
            return
        before = self.wait["before"]
        kind = next((k for k in self.kinds or () if k["id"] == self.wait["kind"]), None)
        for account in kind["accounts"] if kind else ():
            now = (account["state"], account["detail"])
            if before.get(account["id"]) == now:
                continue
            if account["state"] == "working":
                before[account["id"]] = now
            elif account["state"] == "ok":
                return self._end_wait()
            else:
                return self._end_wait(account["detail"] or "That didn't work. Try connecting again.")

    # --- an account's own settings

    def do_account_option(self, kind_id: str, account: str, option: str, value: Any) -> None:
        key = (kind_id, account, option)
        if key in self.saving:
            return
        self.saving[key] = value
        self.problems.pop(kind_id, None)

        def finish(data: dict | None, why: str = "") -> None:
            self.saving.pop(key, None)
            self._listed(data) if data else self.problems.update({kind_id: why})
        self.change("post", f"/setup/accounts/{kind_id}/{in_path(account)}/option", {"id": option, "value": value},
                    finish, lambda why: finish(None, why))
        self.changed()

    def do_account_remove(self, kind_id: str, account: str) -> None:
        self.asking = ""
        self.removing = (kind_id, account)
        self.problems.pop(kind_id, None)

        def finish(data: dict | None, why: str = "") -> None:
            self.removing = None
            self._listed(data) if data else self.problems.update({kind_id: why})
        self.change("delete", f"/setup/accounts/{kind_id}/{in_path(account)}", {},
                    finish, lambda why: finish(None, why))
        self.changed()

    # --- drawing

    def blocks(self) -> tuple:
        self.google.still(self.asking)
        if self.kinds is None:
            if self.offline:
                return (unreachable("Accounts", self.offline, "account_check"),)
            return (waiting("Checking your accounts…"),)
        lost = (spec.Note(self.offline, "warn"),) if self.offline else ()
        cards = tuple(self._card(kind) for kind in self.kinds)
        empty = () if cards else (spec.Note("There is nothing to connect on this computer."),)
        store = self.keyring.blocks() if self.store_needed else ()
        return lost + store + cards + empty + self.target.blocks() + (self.apps.blocks() if self.apps else ())

    def _card(self, kind: dict) -> spec.Card:
        rows: list[Any] = [self._heading(kind)]
        for account in kind["accounts"]:
            rows += self._account(kind, account)
        if self.wait and self.wait["kind"] == kind["id"]:
            rows += self._waiting()
        elif self.form and self.form[0] == kind["id"]:
            rows += self._form(kind)
        if problem := self.problems.get(kind["id"]):
            rows.append(spec.Note(problem, "bad"))
        return spec.Card(tuple(rows), key=f"account:{kind['id']}")

    def _heading(self, kind: dict) -> spec.Row:
        busy = self.sending == kind["id"]
        mine = bool(self.form and self.form[0] == kind["id"]) or bool(self.wait and self.wait["kind"] == kind["id"])
        controls: tuple = ()
        if busy:
            controls = (spec.Spinner("Connecting…"),)
        elif not mine and kind.get("unchecked"):
            return spec.Row(kind["title"], "Harbor couldn't check whether this is connected.", "warn",
                            (button("Check again", "account_check"),))
        elif not mine and (kind["many"] or not kind["accounts"]):
            label = "Add another" if kind["accounts"] else kind["action"]
            controls = (button(label, "account_connect", kind["id"], enabled=not self.sending),)
        return spec.Row(kind["title"], kind["detail"], controls=controls)

    def _account(self, kind: dict, account: dict) -> list[Any]:
        ids = (kind["id"], account["id"])
        question = "account_remove:" + ":".join(ids)
        if self.asking == question and kind["id"] == GOOGLE:
            self.google.check(question)
            return [self.google.ask(f"Remove {account['label']}?", REMOVED_ACCOUNT, "Remove", "account_remove",
                                    *ids, note=self.google.for_account(account["id"]))]
        if self.asking == question:
            return [confirm(f"Remove {account['label']}?", REMOVED.get(kind["connect"], REMOVED_ACCOUNT),
                            "Remove", "account_remove", *ids)]
        state = account["state"]
        controls: list[Any] = []
        if self.removing == ids:
            controls.append(spec.Spinner("Removing…"))
        else:
            if state == "working":
                controls.append(spec.Spinner("Getting ready"))
            elif state == "locked":
                controls.append(spec.Spinner("Unlocking…") if self.keyring.busy else
                                button("Unlock", "account_unlock", ":".join(ids), style="primary"))
            elif state != "ok":
                controls.append(button("Reconnect", "account_connect", *ids, style="primary",
                                       enabled=not self.sending))
            controls.append(button("Remove", "ask", question))
        rows: list[Any] = [spec.Row(account["label"], account["detail"] or STATE_WORDS.get(state, ""),
                                    STATE_TONE.get(state, "muted"), tuple(controls), key=":".join(ids))]
        if state == "locked" and self.unlocking == ":".join(ids):
            if self.keyring.in_file:
                rows += self.keyring.unlock_rows()
            elif self.keyring.problem:
                rows.append(spec.Note(self.keyring.problem, "bad"))
        if self.removing != ids:
            rows += [self._option(ids, option) for option in account["options"]]
        return rows

    def _option(self, ids: tuple[str, str], option: dict) -> spec.Row:
        key = (*ids, option["id"])
        value, free = self.saving.get(key, option["value"]), key not in self.saving
        action = ("account_option", *key)
        if option["kind"] == "choice":
            choices = tuple((c["value"], c["label"]) for c in option["choices"])
            control: Any = spec.Dropdown(option["label"], choices, str(value), action, free)
        else:
            control = spec.Switch(option["label"], bool(value), action, free)
        return spec.Row(option["label"], option["detail"], controls=(control,), key=":".join(key))

    def _form(self, kind: dict) -> list[Any]:
        plain = [f for f in kind["fields"] if not f["advanced"]]
        extra = [f for f in kind["fields"] if f["advanced"]]
        rows = [node for field in plain for node in self._input(kind, field)]
        if extra:
            name = f"account_more:{kind['id']}"
            rows.append(spec.More("More options", name in self.open, ("more", name),
                                  tuple(spec.Card((node,)) if isinstance(node, spec.Row) else node
                                        for field in extra for node in self._input(kind, field))))
        links = (button("How to set this up", "open_link", kind["help_url"], style="link"),) \
            if kind["help_url"].startswith("https://") else ()
        label = "Reconnect" if self.form and self.form[1] else kind["action"]
        free = not self.sending
        rows.append(spec.Controls((button(label, "account_send", kind["id"], style="primary", enabled=free),
                                   button("Cancel", "account_cancel", enabled=free), *links)))
        return rows

    def _input(self, kind: dict, field: dict) -> list[Any]:
        name, ids = self._field(kind, field), (kind["id"], field["id"])
        label = field["label"] + (" (optional)" if field["optional"] else "")
        if field["kind"] == "choice":
            chosen = self.draft(name)
            options = tuple((c["value"], c["label"]) for c in field["choices"])
            shape = spec.Chips if len(options) <= 4 else spec.Dropdown
            about = next((c["detail"] for c in field["choices"] if c["value"] == chosen), "")
            return [spec.Row(label, about or field["help"], under=True, key=name,
                             controls=(shape(label, options, chosen, ("account_choose", *ids)),))]
        if field["kind"] == "path":
            return [spec.Row(label, self.draft(name) or "No folder chosen", key=name,
                             controls=(button("Choose…", "account_folder", *ids),))]
        return [spec.Field(name, label, field["placeholder"], secret=field["kind"] == "password",
                           submit=("account_send", kind["id"]), reset=self.resets, wide=True, show_label=True,
                           help=field["help"])]

    def _paste_rows(self) -> list[Any]:
        name = "account_paste_open"
        send = spec.Spinner("Connecting…") if self.pasting else button("Connect", "account_paste", style="primary")
        inside = (spec.Text(PASTE_HOW),
                  spec.Field(PASTE, "The page's address", secret=True, submit=("account_paste",),
                             reset=self.resets, wide=True, show_label=True),
                  spec.Controls((send,)),
                  *((spec.Note(self.paste_problem, "bad"),) if self.paste_problem else ()))
        return [spec.More("Paste the address instead", name in self.open or bool(self.paste_problem),
                          ("more", name), inside)]

    def _waiting(self) -> list[Any]:
        wait = self.wait or {}
        again = button("Get a new code", "account_connect", wait["kind"], wait["account"], style="primary")
        stop = button("Stop", "account_stop")
        if wait["over"]:
            return [spec.Row("That code has run out", "Ask for a new one to go on.", "warn", (again, stop))]
        if wait["state"] == "open":
            rows = [spec.Row("Finish in your browser", wait["detail"] or "Harbor is waiting for you to sign in.",
                             controls=(spec.Spinner("Waiting"), button("Open the page again", "account_page"), stop),
                             under=True)]
            return rows + self._paste_rows() if wait["kind"] == GOOGLE else rows
        rows: list[Any] = []
        if wait["detail"]:
            rows.append(spec.Text(wait["detail"]))
        if wait["qr"]:
            rows.append(spec.Qr(wait["qr"], "Code to scan with your phone"))
        if wait["code"]:
            rows.append(spec.Text(wait["code"], "title", selectable=True))
        if wait["until"] is not None:
            rows.append(spec.Text(f"This code works for {countdown(wait['until'] - clock())} more.", "footnote"))
        return [*rows, spec.Controls((spec.Spinner("Waiting for it to connect"), stop))]


# --- Slack, Discord and any other chat app the service lists ------------------------------------

CLOUD_NOTE = ("When a cloud model is in use, the messages Harbor reads to answer you can go to that provider. "
              "That includes other people's messages.")
KINDS = {"dm": "Direct message", "group": "Group", "channel": "Channel"}
FILTER_ABOVE = 12


def _erase_message(label: str) -> str:
    return (f"Harbor stops reading {label}. It deletes the messages it kept, the chats you picked and the names it "
            f"learned, and removes its tokens from this computer. {label} itself isn't changed. Earlier Ask chats "
            "that quoted its messages, the log of your requests, the action log and facts learned from them stay. "
            "Delete those separately.")


class ChatAppsPart(Part):
    """GET /platforms. Left out altogether when the service has no such route or no app to list."""

    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.apps: list[dict] = []
        self.busy: set[str] = set()
        self.problems: dict[str, str] = {}
        self.form = ""                                  # the app whose tokens are being typed
        self.picking = ""                               # the app whose chats are listed
        self.chats: dict[str, dict] = {}
        self.sent: dict[str, int] = {}                  # the newest revision sent, by app
        self.shown: dict[str, str] = {}                 # the filter in use, by app
        self.resets = 0
        self.delegate = self.adopt(DelegatePart(ctx, lambda: self.apps))

    def load(self) -> None:
        super().load()
        self.look()

    def leave(self) -> None:
        super().leave()
        for app in self.apps:
            self._take_tokens(app)

    def look(self) -> None:
        self.read("/platforms", self._listed, lambda _why, _status: None)

    def _listed(self, data: dict) -> None:
        # One read from another app's own folder has no tokens to type, and Linux has none of those.
        self.apps = [a for a in data.get("platforms") or () if (a.get("setup") or {}).get("kind") == "tokens"]
        if self.apps:
            self.delegate.look()

    def schedule(self) -> None:
        if any(a["status"]["state"] == "connecting" or a["store"]["state"] == "syncing" for a in self.apps):
            self.later(3)

    def _app(self, app_id: str) -> dict:
        return next(a for a in self.apps if a["id"] == app_id)

    def _answered(self, app_id: str, data: dict) -> None:
        self.busy.discard(app_id)
        if data.get("id") == app_id:
            self.apps = [data if a["id"] == app_id else a for a in self.apps]
            if data["status"]["connected"]:
                self.form = "" if self.form == app_id else self.form
            elif data.get("ok") is False:
                self.problems[app_id] = data["status"]["detail"] or "That didn't work. Check the token and try again."

    def _ask(self, app_id: str, what: str, body: dict) -> None:
        self.busy.add(app_id)
        self.problems.pop(app_id, None)

        def failed(why: str) -> None:
            self.busy.discard(app_id)
            self.problems[app_id] = why
        self.change("post", f"/platforms/{app_id}/{what}", body, lambda data: self._answered(app_id, data), failed)
        self.changed()

    def _take_tokens(self, app: dict) -> dict[str, str]:
        typed = {f["account"]: self.take(f"app_token:{f['account']}").strip() for f in app["setup"]["fields"]}
        self.resets += any(typed.values())
        return {account: token for account, token in typed.items() if token}

    def do_app_open(self, app_id: str) -> None:
        self.form = app_id
        self.problems.pop(app_id, None)
        self.changed()

    def do_app_close(self) -> None:
        if self.form:
            self._take_tokens(self._app(self.form))
        self.form = ""
        self.changed()

    def do_app_save(self, app_id: str) -> None:
        app = self._app(app_id)
        for field in app["setup"]["fields"]:
            if not field["optional"] and not app["credentials"].get(field["account"]) \
                    and not self.draft(f"app_token:{field['account']}").strip():
                self.problems[app_id] = f"{field['label']} is needed."
                return self.changed()
        tokens = self._take_tokens(app)
        if tokens:
            self._ask(app_id, "tokens", {"tokens": tokens})
        else:
            self._ask(app_id, "connect", {})

    def do_app_connect(self, app_id: str) -> None:
        self._ask(app_id, "connect", {})

    def do_app_erase(self, app_id: str) -> None:
        self.asking = ""
        self.chats.pop(app_id, None)
        self.picking = "" if self.picking == app_id else self.picking
        self._ask(app_id, "disconnect", {})

    # --- which chats Harbor reads

    def do_app_pick(self, app_id: str, is_open: bool) -> None:
        self.picking = app_id if is_open else ""
        self.shown.pop(app_id, None)
        self.take("app_filter")
        if is_open:
            self._read_chats(app_id)
        self.changed()

    def _read_chats(self, app_id: str) -> None:
        sent = self.sent.get(app_id)

        def answer(status: int, data: Any) -> None:
            if self.sent.get(app_id) != sent:
                return                                  # a newer pick is on its way
            if 200 <= status < 300 and isinstance(data, dict):
                self.chats[app_id] = data
            else:
                self.problems[app_id] = spec.problem(status, data)
            self.changed()
        self.ctx.api.get(f"/platforms/{app_id}/channels", None, answer)

    def do_app_refresh(self, app_id: str) -> None:
        self.busy.add(app_id)

        def done(data: dict) -> None:
            self.busy.discard(app_id)
            self.chats[app_id] = data

        def failed(why: str) -> None:
            self.busy.discard(app_id)
            self.problems[app_id] = why
        self.change("post", f"/platforms/{app_id}/channels/refresh", {}, done, failed)
        self.changed()

    def do_app_filter(self, app_id: str) -> None:
        self.shown[app_id] = self.draft("app_filter").strip().lower()
        self.changed()

    def do_app_chat(self, app_id: str, chat: str, on: bool) -> None:
        self._choose(app_id, {chat}, on)

    def do_app_all(self, app_id: str, group: str, on: bool) -> None:
        self._choose(app_id, {c["id"] for c in self.chats[app_id]["channels"] if _group(c) == group}, on)

    def _choose(self, app_id: str, ids: set[str], on: bool) -> None:
        held = self.chats[app_id]
        now = set(held["selected"])
        chosen = sorted(now | ids if on else now - ids)
        # The service ignores a revision older than the one it holds, so a late save can't undo a newer one.
        revision = max(held["revision"], self.sent.get(app_id, 0)) + 1
        self.sent[app_id] = revision
        self.chats[app_id] = {**held, "selected": chosen}
        self.problems.pop(app_id, None)

        def done(data: dict) -> None:
            if self.sent[app_id] == revision:
                self.chats[app_id] = data
                self.look()

        def failed(why: str) -> None:
            if self.sent[app_id] == revision:
                self._read_chats(app_id)
                self.problems[app_id] = why
        self.change("post", f"/platforms/{app_id}/channels", {"selected": chosen, "revision": revision}, done, failed)
        self.changed()

    # --- drawing

    def blocks(self) -> tuple:
        if not self.apps:
            return ()
        return (spec.Group("Chat apps", (*(self._card(app) for app in self.apps), spec.Note(CLOUD_NOTE))),
                *self.delegate.blocks())

    def _line(self, app: dict) -> tuple[str, str]:
        status, store = app["status"], app["store"]
        if not status["connected"]:
            bad = status["state"] == "error"
            return status["detail"] or ("Connecting…" if status["state"] == "connecting" else "Not connected"), \
                "bad" if bad else "muted"
        who = "Connected to " + status["account_label"] if status["account_label"] else "Connected"
        if store["state"] == "unavailable":
            return store["reason"] or who + ". Harbor can't read it right now.", "warn"
        if store["state"] == "syncing":
            return who + ". Reading…", "muted"
        count = app["channels"]["selected"]
        return f"{who}. {count} chat{'' if count == 1 else 's'} picked." if count else f"{who}. No chats picked yet.", \
            "muted"

    def _card(self, app: dict) -> spec.Card:
        key = f"app:{app['id']}"
        if self.asking == f"app_erase:{app['id']}":
            return spec.Card((confirm(f"Disconnect {app['label']} and erase it from Harbor?",
                                      _erase_message(app["label"]), "Erase", "app_erase", app["id"]),), key)
        words, tone = self._line(app)
        rows: list[Any] = [spec.Row(app["label"], words, tone, self._controls(app))]
        if self.form == app["id"]:
            rows += self._tokens(app)
        if app["status"]["connected"] and app["capabilities"].get("has_channels", True):
            rows += self._picker(app)
        if problem := self.problems.get(app["id"]):
            rows.append(spec.Note(problem, "bad"))
        return spec.Card(tuple(rows), key)

    def _controls(self, app: dict) -> tuple:
        if app["id"] in self.busy:
            return (spec.Spinner("Working…"),)
        saved = app["credentials"]
        needed = [f["account"] for f in app["setup"]["fields"] if not f["optional"]]
        controls: list[Any] = []
        if self.form != app["id"]:
            if not app["status"]["connected"] and needed and all(saved.get(a) for a in needed):
                controls.append(button("Connect", "app_connect", app["id"], style="primary"))
                controls.append(button("Change token", "app_open", app["id"]))
            else:
                label = "Tokens" if app["status"]["connected"] else "Connect"
                controls.append(button(label, "app_open", app["id"]))
        if app["status"]["connected"] or any(saved.values()):
            controls.append(button("Disconnect and erase", "ask", f"app_erase:{app['id']}"))
        return tuple(controls)

    def _tokens(self, app: dict) -> list[Any]:
        rows: list[Any] = []
        if app["setup"]["steps"] and not app["status"]["connected"]:
            rows.append(spec.Text("\n".join(f"{n}. {step}" for n, step in enumerate(app["setup"]["steps"], 1)),
                                  "footnote"))
        for field in app["setup"]["fields"]:
            kept = app["credentials"].get(field["account"])
            hint = "Saved. Type a new one to replace it." if kept else f"{field['prefix']}…" if field["prefix"] else ""
            rows.append(spec.Field(f"app_token:{field['account']}",
                                   field["label"] + (" (optional)" if field["optional"] else ""), hint, secret=True,
                                   submit=("app_save", app["id"]), reset=self.resets, wide=True, show_label=True,
                                   help=field["help"]))
        free = app["id"] not in self.busy
        rows.append(spec.Controls((button("Save and connect", "app_save", app["id"], style="primary", enabled=free),
                                   button("Cancel", "app_close", enabled=free))))
        return rows

    def _picker(self, app: dict) -> list[Any]:
        app_id, is_open = app["id"], self.picking == app["id"]
        held = self.chats.get(app_id)
        picked = len(held["selected"]) if held else app["channels"]["selected"]
        known = len(held["channels"]) if held else app["channels"]["discovered"]
        controls = [button("Done" if is_open else "Choose…", "app_pick", app_id, not is_open)]
        if is_open:
            controls.insert(0, button("Refresh list", "app_refresh", app_id, enabled=app_id not in self.busy))
        rows: list[Any] = [spec.Row("Chats Harbor reads", f"{picked} of {known} picked." if picked else
                                    "None yet. Harbor reads nothing until you pick.", controls=tuple(controls))]
        if not is_open:
            return rows
        if held is None:
            return [*rows, spec.Controls((spec.Spinner("Getting your chats…"),))]
        if not held["channels"]:
            return [*rows, spec.Note("No chats found yet. Try Refresh list in a moment.")]
        return rows + self._chats(app_id, held)

    def _chats(self, app_id: str, held: dict) -> list[Any]:
        rows: list[Any] = []
        if len(held["channels"]) > FILTER_ABOVE:
            rows.append(spec.Controls((spec.Field("app_filter", "Find a chat", "Find a chat",
                                                  submit=("app_filter", app_id), wide=True),
                                       button("Find", "app_filter", app_id))))
        wanted = self.shown.get(app_id, "")
        shown = [c for c in held["channels"] if wanted in f"{c['label']} {c['group_label']}".lower()]
        for group in dict.fromkeys(_group(c) for c in shown):
            rows.append(spec.Row(group, controls=(button("All", "app_all", app_id, group, True),
                                                  button("None", "app_all", app_id, group, False)),
                                 key=f"group:{group}"))
            for chat in (c for c in shown if _group(c) == group):
                gone = ". Not found any more." if chat["id"] in held["missing"] else ""
                rows.append(spec.Row(chat["label"], KINDS.get(chat["kind"], "Chat") + gone, "muted", (
                    spec.Switch(chat["label"], chat["id"] in held["selected"], ("app_chat", app_id, chat["id"])),),
                    key=f"chat:{chat['id']}"))
        if not shown:
            rows.append(spec.Note("No chat has that name."))
        return [*rows, spec.Note("Turning a chat off erases the messages Harbor kept from it.")]


def _group(chat: dict) -> str:
    return chat["group_label"] or ("Direct messages" if chat["kind"] == "dm" else "Chats")


# --- "People can ask Harbor" (service/delegate/api.py) -----------------------------------------

DELEGATE_SHOWN_LOG = 20
DELEGATE_MIN_DAYS, DELEGATE_MAX_DAYS = 1, 28
DELEGATE_SHARING = ("Free or busy only. Harbor says when you're free or busy, and never what an "
                    "event is, who is in it or where it is.")


def delegate_who(app: str, asker_id: str, where_label: str, name: str) -> str:
    """Fixed words first, then stable user id and where, then display name in quotes."""
    line = f"{app} user {asker_id}"
    if where_label:
        line += f" in {where_label}"
    shown = name.strip()
    if shown:
        line += f", shown as “{shown}”"
    return line


def _delegate_person_status(person: dict) -> str:
    status = str(person.get("status") or "")
    if status == "blocked":
        return "Ignored"
    if status == "once":
        return "Allowed once today"
    if status == "once_expired":
        return "Was allowed once"
    return "Allowed · books without asking" if person.get("auto_accept") else "Allowed"


class DelegatePart(Part):
    """GET /delegate and its mutations (service/delegate/api.py).

    Loaded when ChatAppsPart finds Slack or Discord. Hidden cleanly when the service
    doesn't serve /delegate (404). Every confirmation is asked in place."""

    def __init__(self, ctx: Any, apps: Callable[[], list[dict]]):
        super().__init__(ctx)
        self._apps = apps
        self.available: bool | None = None          # None: not checked yet; False: 404
        self.state: dict | None = None
        self.problem = ""                           # load failure
        self.note = ""                              # last action refusal
        self.busy = False
        self.adding = False
        self.add_platform = "slack"
        self.resets = 0
        self._name_seeded = False

    def leave(self) -> None:
        super().leave()
        self.adding = False

    def look(self) -> None:
        self.read("/delegate", self._known, self._failed)

    def _known(self, data: dict) -> None:
        if "enabled" not in data:
            return
        prev_name = str((self.state or {}).get("owner_name") or "")
        self.available, self.state, self.problem = True, data, ""
        owner = str(data.get("owner_name") or "")
        if not self._name_seeded or self.draft("delegate_owner_name") == prev_name:
            self.drafts["delegate_owner_name"] = owner
            self._name_seeded = True
            self.resets += 1
        platforms = [p.get("id") for p in data.get("platforms") or () if isinstance(p, dict) and p.get("id")]
        if platforms and self.add_platform not in platforms:
            self.add_platform = platforms[0]

    def _failed(self, why: str, status: int) -> None:
        if status == 404:
            self.available, self.state, self.problem = False, None, ""
        elif self.state is None:
            self.available, self.problem = True, why

    def _send(self, path: str, body: dict, *, after: Callable[[], None] | None = None) -> None:
        if self.busy:
            return
        self.busy, self.note = True, ""

        def done(data: dict) -> None:
            self.busy = False
            if "enabled" in data:
                self._known(data)
            self.note = ""
            if after:
                after()

        def failed(why: str) -> None:
            self.busy, self.note = False, why
            self.look()

        self.change("post", path, body, done, failed)
        self.changed()

    def _connected(self, platform_id: str) -> bool:
        app = next((a for a in self._apps() if a.get("id") == platform_id), None)
        return bool(app and (app.get("status") or {}).get("connected"))

    # --- actions

    def do_delegate_check(self) -> None:
        self.problem = ""
        self.look()
        self.changed()

    def do_delegate_enabled(self, on: bool) -> None:
        if on:
            typed = self.draft("delegate_owner_name").strip()
            self._send("/delegate/settings", {"enabled": True, "owner_name": typed})
        else:
            self._send("/delegate/settings", {"enabled": False})

    def do_delegate_save_name(self) -> None:
        typed = self.draft("delegate_owner_name").strip()
        if self.state is not None and typed == str(self.state.get("owner_name") or ""):
            return
        self._send("/delegate/settings", {"owner_name": typed})

    def do_delegate_platform(self, platform_id: str, on: bool) -> None:
        self._send("/delegate/settings", {"platforms": {platform_id: {"enabled": bool(on)}}})

    def do_delegate_in_channel(self, platform_id: str, on: bool) -> None:
        self._send("/delegate/settings", {"platforms": {platform_id: {"in_channel": bool(on)}}})

    def do_delegate_away(self, on: bool) -> None:
        self._send("/delegate/settings", {"away_today": bool(on)})

    def do_delegate_horizon(self, days: int) -> None:
        clamped = max(DELEGATE_MIN_DAYS, min(DELEGATE_MAX_DAYS, int(days)))
        self._send("/delegate/settings", {"horizon_days": clamped})

    def do_delegate_fallback(self, on: bool) -> None:
        self._send("/delegate/settings", {"model_fallback": bool(on)})

    def do_delegate_kind(self, kind_id: str, on: bool) -> None:
        self._send("/delegate/settings", {"kinds": {kind_id: bool(on)}})

    def do_delegate_ask(self, ask_id: str, decision: str) -> None:
        self._send(f"/delegate/asks/{in_path(ask_id)}", {"decision": decision})

    def do_delegate_request(self, request_id: str, approve: bool) -> None:
        self._send(f"/delegate/requests/{in_path(request_id)}", {"decision": "approve" if approve else "decline"})

    def do_delegate_auto_accept(self, key: str, on: bool) -> None:
        self._send("/delegate/people", {"action": "auto_accept", "key": key, "on": bool(on)})

    def do_delegate_remove_person(self, key: str) -> None:
        self.asking = ""
        self._send("/delegate/people", {"action": "remove", "key": key})

    def do_delegate_add_open(self, is_open: bool) -> None:
        self.adding = bool(is_open)
        if not is_open:
            self._clear_add_drafts()
        self.changed()

    def do_delegate_add_platform(self, platform_id: str) -> None:
        self.add_platform = platform_id
        self.changed()

    def _clear_add_drafts(self) -> None:
        for key in ("delegate_add_workspace", "delegate_add_user", "delegate_add_name"):
            self.take(key)
        self.resets += 1

    def do_delegate_add_person(self, block: bool) -> None:
        workspace = self.draft("delegate_add_workspace").strip()
        user = self.draft("delegate_add_user").strip()
        label = self.draft("delegate_add_name")
        if not workspace or not user:
            self.note = "Enter the workspace or server id and the person's user id."
            self.changed()
            return

        def finish() -> None:
            self.adding = False
            self._clear_add_drafts()

        self._send("/delegate/people", {
            "action": "block" if block else "add",
            "platform": self.add_platform,
            "workspace_id": workspace,
            "asker_id": user,
            "name": label,
        }, after=finish)

    def do_delegate_clear_note(self, note_id: str = "") -> None:
        self.asking = ""
        self._send("/delegate/notes/clear", {"id": note_id} if note_id else {})

    def do_delegate_clear_log(self) -> None:
        self.asking = ""
        self._send("/delegate/log/clear", {})

    def do_delegate_reset(self) -> None:
        self.asking = ""
        self._send("/delegate/state/reset", {})

    # --- drawing

    def blocks(self) -> tuple:
        if not self.available:
            return ()
        if self.state is None:
            if self.problem:
                return (spec.Group("People can ask Harbor", (
                    spec.Card((spec.Row("People can ask Harbor", self.problem, "bad",
                                        (button("Check", "delegate_check"),), key="delegate-check"),),
                              key="delegate-main"),), key="delegate"),)
            return ()
        s = self.state
        cards: list[Any] = []
        if s.get("state_problem"):
            cards.append(self._damaged_card(str(s["state_problem"])))
        cards.append(self._main_card(s))
        if s.get("enabled"):
            asks = s.get("asks") or []
            requests = s.get("requests") or []
            if asks or requests:
                cards.append(self._waiting_group(asks, requests))
            cards.append(self._questions_group(s))
            cards.append(self._people_group(s))
            notes = s.get("notes") or []
            if notes:
                cards.append(self._notes_group(notes))
            cards.append(self._log_group(s.get("log") or []))
        return (spec.Group("People can ask Harbor", tuple(cards), key="delegate"),)

    def _damaged_card(self, problem: str) -> spec.Card:
        if self.asking == "delegate_reset":
            return spec.Card((confirm(
                "Start over?",
                "Harbor keeps the damaged file aside and starts an empty list. You'll need to allow people again.",
                "Start over", "delegate_reset"),), key="delegate-damaged")
        return spec.Card((spec.Row(
            "Harbor can't read who may ask",
            f"{problem} The bot answers nobody until you start over.", "bad",
            (button("Start over…", "ask", "delegate_reset", style="danger", enabled=not self.busy),),
            key="delegate-damaged"),), key="delegate-damaged")

    def _main_card(self, s: dict) -> spec.Card:
        enabled = bool(s.get("enabled"))
        owner = str(s.get("owner_name") or "")
        sharing = str(s.get("sharing_text") or DELEGATE_SHARING)
        rows: list[Any] = [
            spec.Row("Answer questions about your free time",
                     sharing if enabled else "Off. The bot says nothing until you turn this on.",
                     controls=(spec.Switch("Answer questions about your free time", enabled,
                                           ("delegate_enabled",), enabled=not self.busy),),
                     key="delegate-enabled"),
        ]
        if self.note:
            rows.append(spec.Note(self.note, "bad"))
        rows.append(spec.Row(
            "Your first name",
            f"The bot calls you {owner}." if owner else "Needed before you turn this on.",
            controls=(
                spec.Field("delegate_owner_name", "Your first name", "First name",
                           submit=("delegate_save_name",), reset=self.resets),
                button("Save", "delegate_save_name", style="primary", enabled=not self.busy),),
            under=True, key="delegate-owner"))
        if enabled:
            for platform in s.get("platforms") or ():
                pid = str(platform.get("id") or "")
                label = str(platform.get("label") or pid)
                p_on = bool(platform.get("enabled"))
                connected = self._connected(pid)
                detail = ("Answering people you allow." if p_on else "Off") if connected else f"Connect {label} above first."
                rows.append(spec.Row(
                    f"Answer on {label}", detail,
                    controls=(spec.Switch(f"Answer on {label}", p_on, ("delegate_platform", pid),
                                          enabled=not self.busy),),
                    key=f"delegate-platform:{pid}"))
                if p_on:
                    in_ch = bool(platform.get("in_channel"))
                    rows.append(spec.Row(
                        "Answer in the channel",
                        "Everyone in the channel sees free or busy answers." if in_ch
                        else "Only the person who asked sees the answer.",
                        controls=(spec.Switch(f"Answer in the channel on {label}", in_ch,
                                              ("delegate_in_channel", pid), enabled=not self.busy, amber=True),),
                        key=f"delegate-channel:{pid}"))
            away = bool(s.get("away_today"))
            rows.append(spec.Row(
                "Away today",
                "The bot says you're away today." if away else "Off",
                controls=(spec.Switch("Away today", away, ("delegate_away",), enabled=not self.busy),),
                key="delegate-away"))
            days = int(s.get("horizon_days") or 14)
            less = ("delegate_horizon", days - 1) if days > DELEGATE_MIN_DAYS else None
            more = ("delegate_horizon", days + 1) if days < DELEGATE_MAX_DAYS else None
            rows.append(spec.Row(
                "How far ahead", f"Free time up to {days} days ahead",
                controls=(spec.Stepper("Days ahead", f"{days} days", less, more),),
                key="delegate-horizon"))
            fallback = bool(s.get("model_fallback"))
            rows.append(spec.Row(
                "Understand other wording",
                "On this computer only. Sees only the question; gives way to Ask." if fallback
                else "Off. Only the usual wording is understood.",
                controls=(spec.Switch("Understand other wording", fallback, ("delegate_fallback",),
                                      enabled=not self.busy),),
                key="delegate-fallback"))
        return spec.Card(tuple(rows), key="delegate-main")

    def _waiting_group(self, asks: list[dict], requests: list[dict]) -> spec.Group:
        rows: list[Any] = []
        for ask in asks:
            aid = str(ask.get("id") or "")
            who = delegate_who(str(ask.get("app") or ""), str(ask.get("asker_id") or ""),
                               str(ask.get("where") or ""), str(ask.get("name") or ""))
            rows.append(spec.Row(
                who, f"Wants to ask: {ask.get('kind') or 'Question'} · {ask.get('when') or ''}".rstrip(" ·"),
                controls=(
                    button("Once", "delegate_ask", aid, "once", enabled=not self.busy),
                    button("Always", "delegate_ask", aid, "always", style="primary", enabled=not self.busy),
                    button("Never", "delegate_ask", aid, "never", style="danger", enabled=not self.busy),),
                under=True, key=f"delegate-ask:{aid}"))
        for req in requests:
            rid = str(req.get("id") or "")
            who = delegate_who(str(req.get("app") or ""), str(req.get("asker_id") or ""),
                               str(req.get("where") or ""), str(req.get("name") or ""))
            when_str = str(req.get("when") or "")
            detail = (f"Wants to move their meeting to {when_str}" if req.get("move")
                      else f"Asks for {int(req.get('minutes') or 0)} minutes, {when_str}")
            rows.append(spec.Row(
                who, detail,
                controls=(
                    button("Approve", "delegate_request", rid, True, style="primary", enabled=not self.busy),
                    button("Decline", "delegate_request", rid, False, enabled=not self.busy),),
                under=True, key=f"delegate-req:{rid}"))
        return spec.Group("Waiting for you", (spec.Card(tuple(rows), key="delegate-waiting"),), key="delegate-waiting")

    def _questions_group(self, s: dict) -> spec.Group:
        rows: list[Any] = []
        for kind in s.get("kinds") or ():
            kid = str(kind.get("id") or "")
            label = str(kind.get("label") or kid)
            rows.append(spec.Row(
                label,
                controls=(spec.Switch(label, bool(kind.get("on")), ("delegate_kind", kid),
                                      enabled=not self.busy, amber=bool(kind.get("acts"))),),
                key=f"delegate-kind:{kid}"))
        rows.append(spec.Note("Meetings need a day and a time, and are only added to your calendar after "
                              "you approve them here (or for someone you let book without asking)."))
        rows.append(spec.Note("Busy means your calendar and Day blocks added to it. Day plans not on your "
                              "calendar don't count, and the bot says it can't check when your calendar wasn't read recently."))
        return spec.Group("What people can ask", (spec.Card(tuple(rows), key="delegate-questions"),),
                          key="delegate-questions")

    def _people_group(self, s: dict) -> spec.Group:
        people = s.get("people") or []
        meetings_on = any(k.get("id") == "request_meeting" and k.get("on") for k in (s.get("kinds") or ()))
        rows: list[Any] = []
        if not people:
            rows.append(spec.Row("Nobody yet", "When someone new asks, they show up here for you to allow.",
                                 key="delegate-nobody"))
        for person in people:
            key = str(person.get("key") or "")
            who = delegate_who(str(person.get("app") or ""), str(person.get("asker_id") or ""),
                               str(person.get("where") or ""), str(person.get("name") or ""))
            if self.asking == f"delegate_remove:{key}":
                rows.append(confirm(
                    f"Remove {who}?",
                    "Anything waiting for them is dropped. If they ask again, they show up here.",
                    "Remove", "delegate_remove_person", key))
                continue
            controls: list[Any] = []
            if person.get("status") == "approved" and meetings_on:
                controls.append(spec.Switch("Book without asking", bool(person.get("auto_accept")),
                                            ("delegate_auto_accept", key), enabled=not self.busy, amber=True))
            controls.append(button("Remove…", "ask", f"delegate_remove:{key}", style="danger", enabled=not self.busy))
            rows.append(spec.Row(who, _delegate_person_status(person), controls=tuple(controls),
                                 under=True, key=f"delegate-person:{key}"))
        if self.adding:
            rows += self._add_person_rows(s)
        else:
            platform_word = "Discord" if self.add_platform == "discord" else "Slack"
            rows.append(spec.Row("Add someone", f"By their {platform_word} user id.",
                                 controls=(button("Add…", "delegate_add_open", True, enabled=not self.busy),),
                                 key="delegate-add"))
        return spec.Group("People", (spec.Card(tuple(rows), key="delegate-people"),), key="delegate-people")

    def _add_person_rows(self, s: dict) -> list[Any]:
        platforms = tuple((str(p["id"]), str(p.get("label") or p["id"]))
                          for p in (s.get("platforms") or ()) if isinstance(p, dict) and p.get("id"))
        rows: list[Any] = []
        if platforms:
            rows.append(spec.Row("App", controls=(
                spec.Chips("App", platforms, self.add_platform, ("delegate_add_platform",), not self.busy),),
                under=True, key="delegate-add-app"))
        ws_hint = "Server id, or dm" if self.add_platform == "discord" else "Workspace id"
        rows.append(spec.Field("delegate_add_workspace", "Workspace or server id", ws_hint,
                               reset=self.resets, wide=True, show_label=True))
        if self.add_platform == "discord":
            rows.append(spec.Note("Direct messages to the bot have no server: allow them with “dm”. "
                                  "Allowing someone in a server doesn't allow their direct messages."))
        rows.append(spec.Field("delegate_add_user", "Their user id", "User id",
                               reset=self.resets, wide=True, show_label=True))
        rows.append(spec.Field("delegate_add_name", "Their name", "Name (optional, for you)",
                               reset=self.resets, wide=True, show_label=True))
        rows.append(spec.Controls((
            button("Allow", "delegate_add_person", False, style="primary", enabled=not self.busy),
            button("Ignore", "delegate_add_person", True, style="danger", enabled=not self.busy),
            button("Cancel", "delegate_add_open", False, enabled=not self.busy),)))
        return rows

    def _notes_group(self, notes: list[dict]) -> spec.Group:
        rows: list[Any] = []
        for note in notes:
            nid = str(note.get("id") or "")
            who = delegate_who(str(note.get("app") or ""), str(note.get("asker_id") or ""),
                               str(note.get("where") or ""), str(note.get("name") or ""))
            detail = "\n".join(x for x in (str(note.get("when") or ""), str(note.get("text") or "")) if x)
            rows.append(spec.Row(
                f"From {who}", detail,
                controls=(button("Clear", "delegate_clear_note", nid, enabled=not self.busy),),
                key=f"delegate-note:{nid}"))
        if self.asking == "delegate_clear_notes":
            rows.append(confirm("Clear every note?", "They can't be brought back.",
                                "Clear all", "delegate_clear_note", ""))
        else:
            rows.append(spec.Note("Notes are what people wrote. Harbor never acts on them."))
            rows.append(spec.Controls((
                button("Clear all…", "ask", "delegate_clear_notes", style="danger", enabled=not self.busy),),
                align="end"))
        return spec.Group("Notes for you", (spec.Card(tuple(rows), key="delegate-notes"),), key="delegate-notes")

    def _log_group(self, log_lines: list[dict]) -> spec.Group:
        rows: list[Any] = []
        if not log_lines:
            rows.append(spec.Row("Nothing yet", "Every question and what Harbor said shows here.",
                                 key="delegate-log-empty"))
        for idx, line in enumerate(log_lines[:DELEGATE_SHOWN_LOG]):
            who = delegate_who(str(line.get("app") or ""), str(line.get("asker_id") or ""),
                               "", str(line.get("name") or ""))
            head = " · ".join(x for x in (str(line.get("when") or ""), who) if x)
            title = " · ".join(x for x in (str(line.get("kind") or ""), str(line.get("outcome") or "")) if x)
            parts: list[str] = []
            if head:
                parts.append(head)
            if line.get("shared"):
                parts.append(f"Shared: {line['shared']}")
            elif line.get("reason"):
                parts.append(f"Not shared: {line['reason']}")
            if line.get("note"):
                parts.append(f"Their note: {line['note']}")
            rows.append(spec.Row(title or "Question", "\n".join(parts), key=f"delegate-log:{idx}"))
        if log_lines:
            if self.asking == "delegate_clear_log":
                rows.append(confirm(
                    "Clear Recent questions?",
                    "The list is emptied. Notes and the people you allowed stay.",
                    "Clear all", "delegate_clear_log"))
            else:
                rows.append(spec.Controls((
                    button("Clear all…", "ask", "delegate_clear_log", style="danger", enabled=not self.busy),),
                    align="end"))
        return spec.Group("Recent questions", (spec.Card(tuple(rows), key="delegate-log"),), key="delegate-log")
