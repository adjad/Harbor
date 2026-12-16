"""Settings › Privacy › Accounts: the other addresses each mail account may send from.

GET /providers/mail/aliases lists every connected mail account; PUT
/providers/mail/aliases/{account} replaces one account's whole list ([] clears it). The service
cleans what is typed (trims, lower-cases, drops repeats and the account's own address), so what
is shown after saving is its answer, not what was typed.

IMPORTANT rules:
- Nothing is drawn until the service answers: an older service without the route shows nothing.
- One account is changed at a time, and a list is shown as saved only from the service's answer.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from . import spec
from .accounts import Part, button

PATH = "/providers/mail/aliases"
ABOUT = "Other addresses an account can send from, such as an alias you set up with your mail provider."
CANNOT_SEND = "Harbor doesn't send from this account."
LONGEST = 200                       # characters of a service sentence shown here
HIDDEN = "now an account of its own, so not used here"
SHARED = "not used here: another account has it too"


def box(account: str) -> str:
    return f"alias:{account}"


def addresses(text: str) -> list[str]:
    return [part for part in re.split(r"[\s,;]+", text) if part]


class AliasesPart(Part):
    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.accounts: list[dict] | None = None     # the service's answer
        self.most = 20
        self.editing = ""                           # the account whose list is open
        self.saving = False
        self.problem = ""
        self.resets = 0

    def load(self) -> None:
        super().load()
        self.look()

    def leave(self) -> None:
        super().leave()
        self._close()

    def look(self) -> None:
        def failed(_why: str, status: int) -> None:
            if status == 404:
                self.accounts = None
        self.read(PATH, self._known, failed)

    def _known(self, data: dict) -> None:
        rows = data.get("accounts")
        if not isinstance(rows, list):
            return
        self.accounts = [{"account": str(row.get("account") or ""),
                          "aliases": [str(a) for a in row.get("aliases") or () if isinstance(a, str)],
                          "hidden": [str(a) for a in row.get("hidden") or () if isinstance(a, str)],
                          "can_send": bool(row.get("can_send"))}
                         for row in rows if isinstance(row, dict) and row.get("account")]
        if isinstance(data.get("most"), int) and data["most"] > 0:
            self.most = data["most"]
        if self.editing and not any(row["account"] == self.editing for row in self.accounts):
            self._close()

    def _close(self) -> None:
        if self.editing:
            self.take(box(self.editing))
        self.editing, self.problem = "", ""
        self.resets += 1

    def _row(self, account: str) -> dict | None:
        return next((row for row in self.accounts or () if row["account"] == account), None)

    # --- changing one account's list

    def do_alias_edit(self, account: str) -> None:
        row = self._row(account)
        if self.saving or not row or not row["can_send"]:
            return
        self._close()
        self.editing = account
        self.drafts[box(account)] = "\n".join(row["aliases"])
        self.resets += 1
        self.changed()

    def do_alias_cancel(self) -> None:
        if not self.saving:
            self._close()
            self.changed()

    def do_alias_save(self) -> None:
        account = self.editing
        if self.saving or not account:
            return
        wanted = addresses(self.draft(box(account)))
        # The service counts what is left once repeats and the account's own address are dropped.
        if len({a.lower() for a in wanted} - {account.lower()}) > self.most:
            self.problem = f"An account can have up to {self.most} other addresses."
            return self.changed()
        self.saving, self.problem = True, ""

        def done(data: dict) -> None:
            self.saving = False
            self._close()
            self._known(data)

        def failed(why: str) -> None:
            self.saving, self.problem = False, why if len(why) <= LONGEST else "That didn't work. Try again."
            if self.refusal == 404:                 # no longer connected
                self.look()
        self.change("put", f"{PATH}/{quote(account, safe='@')}", {"aliases": wanted}, done, failed)
        self.changed()

    # --- drawing

    def blocks(self) -> tuple:
        if not self.accounts:
            return ()
        rows: list[Any] = [spec.Row("Send as", ABOUT)]
        for row in self.accounts:
            account = row["account"]
            if account == self.editing:
                rows += self._editing(row)
                continue
            if not row["can_send"]:
                detail, controls = CANNOT_SEND, ()
            else:
                detail = ", ".join(row["aliases"]) or "Only this address"
                controls = (button("Change", "alias_edit", account, enabled=not self.saving),)
            rows.append(spec.Row(account, detail, controls=controls, key=f"alias:{account}"))
            rows += self._hidden(row)
        return (spec.Card(tuple(rows), key="send-as"),)

    def _hidden(self, row: dict) -> list[Any]:
        """Saved aliases that don't count: one that is now a connected account, or one that old
        data saved on two accounts."""
        accounts = {other["account"].lower() for other in self.accounts or ()}
        own = [a for a in row["hidden"] if a.lower() in accounts]
        shared = [a for a in row["hidden"] if a.lower() not in accounts]
        return [spec.Note(f"{', '.join(found)}: {why}.") for found, why in ((own, HIDDEN), (shared, SHARED)) if found]

    def _editing(self, row: dict) -> list[Any]:
        account = row["account"]
        send = spec.Spinner("Saving…") if self.saving else button("Save", "alias_save", style="primary")
        return [*self._hidden(row), spec.Field(box(account), f"Addresses {account} can also send from", "one address a line",
                           multiline=True, reset=self.resets, wide=True, show_label=True,
                           help=f"Up to {self.most}. Leave it empty to send only from {account}."),
                spec.Controls((send, button("Cancel", "alias_cancel", enabled=not self.saving))),
                *([spec.Note(self.problem, "bad")] if self.problem else [])]
