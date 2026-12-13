"""Changing the passphrase of Harbor's own password file (POST /linux/secrets/passphrase).

Offered only when GET /linux/secrets says the passwords are in that file: the desktop's keyring
has no passphrase of Harbor's.

IMPORTANT rules:
- The three boxes are read with `take` as the change is sent, and on Cancel and when the page is
  hidden: afterwards no passphrase is in a draft, in this part or in what the page shows. Each
  box is emptied on screen by raising `resets`.
- The passphrases go only in the POST body, never in a path, a setting or a message.
- After a wrong passphrase the service waits up to 4 s before it answers, so the button turns
  into a spinner and a second press does nothing.
- A change the service couldn't check leaves the file locked: the card then asks for the new
  passphrase to unlock it, as any locked file does.
"""
from __future__ import annotations

from typing import Any

from . import spec
from .accounts import KeyringPart, button

PATH = "/linux/secrets/passphrase"
OWNER = "secrets"
BOXES = (f"{OWNER}_old", f"{OWNER}_new", f"{OWNER}_new_again")
ABOUT = "Your saved passwords are kept in a file that opens with your passphrase."
NO_RECOVERY = "Harbor can't recover a passphrase you forget. If you forget it, you connect your accounts again."
CHANGED = "Your passphrase is changed."
SAME = "That is your current passphrase. Choose a new one."


class PassphrasePart(KeyringPart):
    def __init__(self, ctx: Any):
        super().__init__(ctx, OWNER)
        self.changing = False                       # the boxes are open
        self.said = ""                              # how the last change ended
        self.opened = self._unlocked

    def leave(self) -> None:
        super().leave()
        self._close()
        self.changed()                              # the hidden boxes are emptied now, not at the next show

    def _empty(self) -> None:
        for box in BOXES:
            self.take(box)
        self.resets += 1

    def _close(self) -> None:
        self._empty()
        self.changing = False

    def _unlocked(self) -> None:
        self.problem, self.changing = "", False

    # --- the change

    def do_secrets_change_open(self) -> None:
        self.changing, self.problem, self.said = True, "", ""
        self.changed()

    def do_secrets_change_cancel(self) -> None:
        if self.busy:
            return
        self._close()
        self.problem = ""
        self.changed()

    def do_secrets_change(self) -> None:
        old, new, again = (self.take(box) for box in BOXES)
        self.resets += 1
        if self.busy or not self.changing:
            return self.changed()
        if not old:
            self.problem = "Type your current passphrase."
        elif not new:
            self.problem = "Choose a new passphrase."
        elif new != again:
            self.problem = "The new passphrases don't match. Type the same one twice."
        elif new == old:
            self.problem = SAME
        else:
            return self._send_change({"old": old, "new": new})
        self.changed()

    def _send_change(self, body: dict) -> None:
        self.busy, self.problem, self.said = True, "", ""

        def done(data: dict) -> None:
            self.busy, self.changing, self.said = False, False, CHANGED
            self.known(data)

        def failed(why: str) -> None:
            self.busy, self.problem = False, why
            if self.refusal in (409, 423):
                self.look()                         # no file any more, or the file is locked now
        self.change("post", PATH, body, done, failed)
        self.changed()

    # --- drawing

    def blocks(self) -> tuple:
        if not self.in_file:
            return ()
        state = self.state["state"]
        if state == "locked":
            return super().blocks()
        if state != "ready":
            return ()
        rows: list[Any] = [spec.Row("Passphrase", ABOUT, controls=() if self.changing else (
            button("Change passphrase", f"{OWNER}_change_open"),))]
        if self.said and not self.changing:
            rows.append(spec.Note(self.said, "good"))
        if self.changing:
            rows += [self._change_box(0, "Current passphrase"), self._change_box(1, "New passphrase"),
                     self._change_box(2, "The new passphrase again", submit=True),
                     spec.Note(NO_RECOVERY),
                     spec.Controls((spec.Spinner("Checking your passphrase…"),) if self.busy else (
                         button("Change passphrase", f"{OWNER}_change", style="primary"),
                         button("Cancel", f"{OWNER}_change_cancel"))),
                     *([spec.Note(self.problem, "bad")] if self.problem else [])]
        return (spec.Card(tuple(rows), key="secrets-passphrase"),)

    def _change_box(self, which: int, label: str, submit: bool = False) -> spec.Field:
        return spec.Field(BOXES[which], label, secret=True, submit=(f"{OWNER}_change",) if submit else None,
                          reset=self.resets, wide=True, show_label=True)
