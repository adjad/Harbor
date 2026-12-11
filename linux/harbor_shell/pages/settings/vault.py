"""The vault: Harbor's own files, encrypted whenever Harbor isn't running. Off unless the person turns it on.

IMPORTANT rules:
- Nothing is drawn until the service says there is a vault to offer (GET /linux/vault).
- Turning it on or off only asks: the work is done as Harbor starts, so it is never drawn as
  done before the service says so.
- The recovery key is fetched when the person presses Show, is kept in no draft and no setting,
  and is dropped when the page is hidden.
"""
from __future__ import annotations

from typing import Any

from . import spec
from .accounts import Part, button, confirm

PATH = "/linux/vault"
KEY_SAVED = "vaultKeySaved"         # a setting: the person said they kept the recovery key
TURN_ON = ("Harbor encrypts its files as it starts, and opens them with a key kept with your saved passwords. You also "
           "get a recovery key. If you lose both, nobody can open the files.")
TURN_OFF = "Harbor's files go back to being ordinary files that other programs on this computer can read."
WAITING = {"on": "Harbor encrypts its files the next time it starts.",
           "off": "Harbor decrypts its files the next time it starts."}


class VaultPart(Part):
    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.state: dict | None = None
        self.recovery = ""                          # on screen only
        self.busy, self.problem = "", ""

    def load(self) -> None:
        super().load()
        self.look()

    def leave(self) -> None:
        super().leave()
        self.recovery = ""

    def look(self) -> None:
        def failed(_why: str, status: int) -> None:
            if status == 404:
                self.state = None
        self.read(PATH, self._known, failed)

    def _known(self, data: dict) -> None:
        self.state = data if "state" in data else None

    # --- turning it on and off

    def do_vault_turn(self, on: bool) -> None:
        self.asking, self.problem = "vault_on" if on else "vault_off", ""
        self.changed()

    def do_vault_ask(self, on: bool) -> None:
        """Ask the service for it, or take back what was asked before."""
        if self.busy:
            return
        self.asking, self.busy, self.problem = "", "One moment…", ""

        def done(data: dict) -> None:
            self.busy = ""
            self._known(data)
            if data.get("pending") == "on":
                self.ctx.save_setting(KEY_SAVED, False)     # a new vault has a new key

        def failed(why: str) -> None:
            self.busy, self.problem = "", why
            self.look()
        self.change("post", PATH, {"on": on}, done, failed)
        self.changed()

    def do_vault_restart(self) -> None:
        if self.busy:
            return
        self.busy, self.problem = "Restarting Harbor…", ""

        def done(problem: str) -> None:
            self.busy, self.problem = "", problem
            self.look()
            self.changed()
        self.ctx.shell.restart_service(done)
        self.changed()

    # --- the recovery key

    def do_vault_key(self) -> None:
        if self.busy:
            return
        self.busy, self.problem = "One moment…", ""

        def done(data: dict) -> None:
            self.busy = ""
            if self.here:                           # never kept for a page that was closed meanwhile
                self.recovery = str(data.get("recovery_key") or "")

        def failed(why: str) -> None:
            self.busy, self.problem = "", why
        self.change("post", f"{PATH}/recovery_key", {}, done, failed)
        self.changed()

    def do_vault_key_copy(self) -> None:
        if self.recovery:
            self.ctx.copy(self.recovery)

    def do_vault_key_hide(self) -> None:
        self.recovery = ""
        self.changed()

    def do_vault_key_saved(self) -> None:
        self.ctx.save_setting(KEY_SAVED, True)
        self.do_vault_key_hide()

    # --- drawing

    def blocks(self) -> tuple:
        if self.state is None:
            return ()
        rows = [*self._main(), *self._key()]
        if self.state.get("problem"):
            rows.append(spec.Note(self.state["problem"], "warn"))
        if self.problem:
            rows.append(spec.Note(self.problem, "bad"))
        if self.busy:
            rows.append(spec.Controls((spec.Spinner(self.busy),)))
        return (spec.Card(tuple(rows), key="vault"),)

    def _main(self) -> list[Any]:
        title, state, free = "Encrypt Harbor's files", self.state, not self.busy
        if self.asking == "vault_on":
            return [confirm("Encrypt Harbor's files?", TURN_ON, "Turn on", "vault_ask", True, danger=False)]
        if self.asking == "vault_off":
            return [confirm("Stop encrypting Harbor's files?", TURN_OFF, "Turn off", "vault_ask", False)]
        pending = state.get("pending")
        if pending in WAITING:
            return [spec.Row(title, WAITING[pending], controls=(
                button("Cancel", "vault_ask", pending == "off", enabled=free),
                button("Restart Harbor", "vault_restart", style="primary", enabled=free)))]
        if state["state"] == "off":
            if not state.get("available"):
                return [spec.Row(title, state.get("detail", ""))]
            turn = (button("Turn on", "vault_turn", True, enabled=free),) if state.get("can_turn_on") else ()
            return [spec.Row(title, "Keeps them unreadable while Harbor isn't running.", controls=turn)]
        turn = (button("Turn off", "vault_turn", False, enabled=free),) if state.get("can_turn_off") else ()
        if state["state"] == "active" and state.get("open"):
            return [spec.Row(title, "On. Nobody can read them while Harbor isn't running.", controls=turn)]
        return [spec.Row(title, "Harbor hasn't finished this yet.", "warn", turn)]

    def _key(self) -> list[Any]:
        if self.state["state"] != "active" or not self.state.get("open"):
            return []
        saved = self.ctx.setting(KEY_SAVED, False) is True
        if not self.recovery:
            detail = "Opens your files if this computer loses its saved passwords." if saved else \
                "Save it now, somewhere other than this computer. Without it, a lost key means lost files."
            return [spec.Row("Recovery key", detail, "plain" if saved else "warn",
                             (button("Show", "vault_key", enabled=not self.busy),))]
        return [spec.Row("Recovery key", "Write it down, or keep it in a password manager on another device."),
                spec.Text(self.recovery, "mono", selectable=True),
                spec.Controls((button("Copy", "vault_key_copy"), button("Hide", "vault_key_hide"),
                               button("I saved it", "vault_key_saved", style="primary")))]
