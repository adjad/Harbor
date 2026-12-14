"""Connecting a cloud model, and choosing what it answers.

The order is: save the key in this computer's keyring (POST /linux/secrets/key), then let the
service test it and save the connection (POST /inference/cloud). What goes to a provider is
asked about once for each provider and kind of work, as the Mac app does. Everything is asked
about every time, because it also sends mail and chats while Harbor's window is closed.

IMPORTANT rules:
- The key and the passphrase are read with `take` as they are sent and are never kept here.
- A yes counts only for exactly what was on screen: who, the address, the model and the work.
  If any of it has changed since, the person is asked again.
- A key is saved under a new name before it is tested. Its name goes on a list in the shell's
  settings first, so one that is never used is removed later, even after a crash. A key the
  saved connection uses is never removed.
"""
from __future__ import annotations

import uuid
from typing import Any, Callable
from urllib.parse import urlsplit

from ...logic.cloud_words import in_background, until_restart
from . import spec
from .accounts import KeyringPart, Part, button, confirm, unreachable, waiting

PROVIDERS = {                       # id: (words, what the service calls it, address, path)
    "openrouter": ("OpenRouter", "openrouter", "https://openrouter.ai", "/api/v1"),
    "gemini": ("Gemini API", "gemini", "https://generativelanguage.googleapis.com", "/v1beta/openai"),
    "custom": ("Another provider", "openai-compatible", "", "/v1"),
}
CONSENTS = "HarborCloudConsents"
UNUSED_KEYS = "HarborCloudUnusedKeys"
EVERYTHING, SUPER = "everything", "super_model"
KINDS = {
    EVERYTHING: ("Everything", "Ask, Brief, Day and all background work, also while Harbor's window is closed."),
    "reasoning": ("Reasoning", "Questions that need more thought."),
    "coding": ("Coding", "Writing and fixing code."),
    "research": ("Research", "Planning and writing up Research."),
    SUPER: ("Super Model", "Questions that an automatic check finds not to be private."),
}
ROLE_WINDOW, ALL_WINDOW = 262_144, 1_048_576        # the service's own limits
FIRST_WINDOW, FIRST_ALL_WINDOW = 16_384, 131_072
LEAST_WINDOW = 4096
CHANGED = "Something changed after Harbor asked, so please read this again."

FREE_GEMINI = ("On a free Gemini API key, outside the EEA, Switzerland and the UK, Google may use what Harbor sends "
               "to improve its products. That includes other people's mail and messages, and people at Google may "
               "read it. Use a key from a project with billing turned on.")
OPENROUTER = ("OpenRouter passes what Harbor sends to the company that runs the model you pick. Harbor asks it to use "
              "only companies that don't keep it or train on it.")


def _host(address: str) -> str:
    try:
        return (urlsplit(address.strip()).hostname or "").lower()
    except ValueError:
        return ""


def split_address(text: str) -> tuple[str, str] | None:
    """"https://api.example.test/v1" as its origin and path, or None when it can't be used."""
    text = text.strip()
    try:
        parts = urlsplit(text if "://" in text else f"https://{text}")
        port = f":{parts.port}" if parts.port else ""
    except ValueError:
        return None
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.query \
            or parts.fragment or " " in text:
        return None
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return f"https://{host}{port}", parts.path.rstrip("/") or PROVIDERS["custom"][3]


def origin(address: str) -> str:
    """A key is saved for an address without its path."""
    split = split_address(address)
    return split[0] if split else address.rstrip("/")


def preset_of(settings: dict) -> str:
    if settings["provider"] in ("openrouter", "gemini"):
        return settings["provider"]
    return next((p for p, row in PROVIDERS.items() if row[2] and _host(row[2]) == _host(settings["base_url"])),
                "custom")


def provider_key(provider: str, base_url: str) -> str:
    """Who a yes was given to: a yes for one host never covers another."""
    return f"{provider}|{_host(base_url)}"


def sends(kind: str, name: str) -> str:
    if kind == EVERYTHING:
        return (f"Everything Harbor reads to answer you goes to {name}: your questions, your voice recordings and "
                "meeting audio, and the mail, messages, calendar, reminders, notes, files, pictures and screen "
                "captures it uses for them. " + in_background(name))
    if kind == SUPER:
        return (f"Super Model sends your questions to {name} when an automatic check finds they aren't private, with "
                "the public web results Harbor found for them. The check can miss something.")
    if kind == "research":
        return (f"Research sends your questions, its web searches and the text of the pages it reads to {name}.")
    also = " Research uses it too unless it has its own model." if kind == "coding" else ""
    return (f"{KINDS[kind][0]} questions and the conversation so far go to {name}. That can include mail, messages "
            f"and files Harbor quoted.{also}")


def consent_message(kinds: list[str], name: str, gemini: bool) -> str:
    lines = [sends(kind, name) for kind in kinds]
    lines.append(f"{name}'s terms for your key apply, and it may charge for what you use. "
                 "You can turn this off in Settings › Models at any time.")
    return " ".join([*lines, FREE_GEMINI] if gemini else lines)


class CloudPart(Part):
    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.keyring = self.adopt(KeyringPart(ctx, "cloud"))
        self.keyring.opened = self._opened
        self.alone = False                          # no model can run on this computer
        self.settings: dict | None = None
        self.offline, self.problem = "", ""
        self.busy = ""                              # what is being done, in words
        self.changing = False                       # the form is open over a saved connection
        self.preset = "openrouter"
        self.window = 0                             # 0: the usual size for what is chosen
        self.picked: set[str] = set()               # what the first connection will be used for
        self.asked: dict | None = None              # exactly what the question on screen is about
        self.asked_again = False
        self.staged: dict | None = None             # a key saved but not in use yet: name and address
        self.resets = 0
        self.looks = 0                              # reads left to find the service after a restart
        self.key_left = False
        self.saved: Callable[[], None] = lambda: None       # the page's own follow-up to a change

    def prefer(self, kind: str) -> None:
        """Setup chooses this for a computer too slow for a model of its own. It is still asked about."""
        if not self.connected:
            self.picked = {kind}

    # --- loading

    def load(self) -> None:
        super().load()
        self.look()

    def leave(self) -> None:
        super().leave()
        self.resets += bool(self.take("cloud_key"))
        if not self.busy:
            self.staged = None                  # not used after all: the next visit removes it

    def look(self) -> None:
        self.looks = max(0, self.looks - 1)
        self.read("/inference/cloud", self._known, self._unknown)

    def _unknown(self, why: str, _status: int) -> None:
        if not self.looks:
            self.offline = why

    def _known(self, data: dict) -> None:
        self.offline, self.looks = "", 0
        self.settings = data
        if not self.busy:
            self._drop_unused_keys()

    def schedule(self) -> None:
        if self.looks:
            self.later(1)

    def _opened(self) -> None:
        self.problem = ""
        self._drop_unused_keys()

    def do_cloud_check(self) -> None:
        self.offline = ""
        self.look()
        self.changed()

    @property
    def connected(self) -> bool:
        return bool(self.settings and self.settings["enabled"])

    @property
    def everything(self) -> bool:
        return self.connected and bool(self.settings["everything"])

    def _kinds_on(self) -> set[str]:
        if not self.connected:
            return set(self.picked)
        return set(self.settings["roles"]) | ({SUPER} if self.settings["super_model_enabled"] else set())

    # --- who and what

    def _where(self) -> tuple[str, str, str] | None:
        """(what the service calls the provider, address, path) for the form, or None."""
        _, provider, address, path = PROVIDERS[self.preset]
        if address:
            return provider, address, path
        split = split_address(self.draft("cloud_address"))
        return (provider, *split) if split else None

    def _name(self) -> str:
        if self.connected and not self.changing:
            if preset_of(self.settings) != "custom":
                return PROVIDERS[preset_of(self.settings)][0]
            return _host(self.settings["base_url"])
        if self.preset != "custom":
            return PROVIDERS[self.preset][0]
        where = self._where()
        return _host(where[1]) if where else "your provider"

    def _consent_key(self) -> str:
        if self.connected and not self.changing:
            return provider_key(self.settings["provider"], self.settings["base_url"])
        where = self._where()
        return provider_key(where[0], where[1]) if where else ""

    def _missing(self, kinds: set[str]) -> list[str]:
        given = self.ctx.setting(CONSENTS, []) or []
        return [kind for kind in KINDS if kind in kinds
                and (kind == EVERYTHING or f"{self._consent_key()}#{kind}" not in given)]

    def _question(self, kinds: list[str]) -> dict:
        """Everything a yes to these kinds of work would be a yes to, as it is now."""
        if self.connected and not self.changing:
            where = (self.settings["provider"], self.settings["base_url"], self.settings["api_prefix"])
            model = self.settings["model_id"]
        else:
            where, model = self._where(), self.draft("cloud_model").strip()
        return {"kinds": kinds, "key": self._consent_key(), "name": self._name(), "where": where, "model": model,
                "uses": sorted(self._kinds_on())}

    def _ask(self, asking: str, kinds: list[str], again: bool = False) -> None:
        self.asking, self.asked, self.asked_again = asking, self._question(kinds), again

    def _agree(self, asked: dict) -> None:
        given = list(self.ctx.setting(CONSENTS, []) or [])
        new = [f"{asked['key']}#{kind}" for kind in asked["kinds"]]
        self.ctx.save_setting(CONSENTS, given + [entry for entry in new if entry not in given])

    def _window(self, kinds: set[str]) -> int:
        usual = FIRST_ALL_WINDOW if EVERYTHING in kinds else FIRST_WINDOW
        return min(self.window or usual, ALL_WINDOW if EVERYTHING in kinds else ROLE_WINDOW)

    # --- the form

    def do_cloud_provider(self, preset: str) -> None:
        self.preset, self.problem = preset, ""
        if self.asking == "cloud_connect" or self.asking.startswith("cloud_kind:"):
            self.asking = ""                # a question about one provider is never answered for another
        self.resets += bool(self.take("cloud_key"))
        self.changed()

    def do_cloud_window(self, window: int) -> None:
        self.window = window
        self.changed()

    def do_cloud_change(self) -> None:
        self.changing, self.problem = True, ""
        self.preset, self.window = preset_of(self.settings), self.settings["context_window"]
        self.drafts["cloud_address"] = (self.settings["base_url"] + self.settings["api_prefix"]
                                        if self.preset == "custom" else "")
        self.drafts["cloud_model"] = self.settings["model_id"]
        self.resets += 1
        self.changed()

    def do_cloud_keep(self) -> None:
        self.changing, self.problem, self.window = False, "", 0
        self.take("cloud_key")
        self.resets += 1
        self._drop_unused_keys()
        self.changed()

    def _kept_key(self, address: str) -> str:
        """The name of a key already saved for this address, "" for none."""
        if self.staged and self.staged["base_url"] == address:
            return self.staged["name"]
        if self.connected and origin(self.settings["base_url"]) == address:
            return self.settings["credential_name"]
        return ""

    def _not_ready(self) -> str:
        where = self._where()
        if where is None:
            return "Type the provider's address. It starts with https://."
        if not self.draft("cloud_key").strip() and not self._kept_key(where[1]):
            return "Paste the key from your provider first."
        if not self.draft("cloud_model").strip():
            return "Type the name of the model to use."
        if self.draft("cloud_key").strip() and self.keyring.state and not self.keyring.ready:
            return "Harbor can't save the key yet. Finish the step above first."
        return ""

    def do_cloud_connect(self) -> None:
        if self.busy:
            return
        self.problem = self._not_ready()
        if not self.problem:
            if missing := self._missing(self._kinds_on()):
                self._ask("cloud_connect", missing)
            else:
                self._connect()
        self.changed()

    def do_cloud_connect_yes(self) -> None:
        asked, self.asking, self.asked = self.asked, "", None
        if self.busy or asked is None:
            return self.changed()
        self.problem = self._not_ready()            # the form can change while the question is up
        if not self.problem:
            missing = self._missing(self._kinds_on())
            if asked == self._question(missing):
                self._agree(asked)
                self._connect()
            elif missing:
                self._ask("cloud_connect", missing, again=True)
            else:
                self._connect()                     # nothing here is new: each part had its own yes
        self.changed()

    def _connect(self) -> None:
        provider, address, path = self._where()
        kinds = self._kinds_on()
        body = {"provider": provider, "base_url": address, "api_prefix": path,
                "model_id": self.draft("cloud_model").strip(), **self._uses(kinds)}
        key = self.take("cloud_key").strip()
        self.resets += 1
        if not key:
            return self._test({**body, "credential_name": self._kept_key(address)})
        name = f"cloud-{uuid.uuid4().hex}"
        self._list_unused([*self._unused(), [name, address]])
        self.busy = "Saving the key…"

        def saved(data: dict) -> None:
            self.keyring.known(data)
            self.staged = {"name": name, "base_url": address}
            self._test({**body, "credential_name": name})

        def failed(why: str) -> None:
            self.busy, self.problem = "", why
            self._list_unused([row for row in self._unused() if row[0] != name])
            self.keyring.refused(self.refusal, why)
        self.change("post", "/linux/secrets/key", {"kind": "cloud", "name": name, "base_url": address, "key": key},
                    saved, failed)

    def _uses(self, kinds: set[str]) -> dict:
        if EVERYTHING in kinds:
            kinds = {EVERYTHING}
        return {"roles": sorted(kinds - {SUPER}), "super_model_enabled": SUPER in kinds,
                "context_window": self._window(kinds)}

    def _test(self, body: dict) -> None:
        self.busy = f"Testing {self._name()}…"
        self.change("post", "/inference/cloud", body, self._saved, self._unsaved)

    def _saved(self, data: dict) -> None:
        self.busy, self.changing, self.staged, self.window = "", False, None, 0
        old = self.settings
        if old and old["enabled"] and old["credential_name"] != data["credential_name"]:
            self._list_unused([*self._unused(), [old["credential_name"], origin(old["base_url"])]])
        self._known(data)
        self._finish(data)

    def _unsaved(self, why: str) -> None:
        """The service can save and still fail to answer, so only a fresh read says what it holds."""
        self.busy, self.problem = "", why

        def known(data: dict) -> None:
            if self.staged and data["enabled"] and data["credential_name"] == self.staged["name"]:
                self._saved(data)
            else:
                self._known(data)
        self.read("/inference/cloud", known, lambda _why, _status: None)

    def _finish(self, data: dict) -> None:
        self.saved()
        if data.get("restart_required"):
            self._restart()

    # --- restarting

    def do_cloud_restart(self) -> None:
        if not self.busy:
            self._restart()
            self.changed()

    def _restart(self) -> None:
        self.busy, self.problem = "Restarting Harbor…", ""

        def done(problem: str) -> None:
            self.busy, self.problem = "", problem
            if not problem:
                self.looks = 20
                self.look()
                self.saved()
            self.changed()
        self.ctx.shell.restart_service(done)

    # --- what it is used for

    def do_cloud_kind(self, kind: str, on: bool) -> None:
        self.problem = ""
        if on and self._missing({kind}) and self._consent_key():
            self._ask(f"cloud_kind:{kind}", [kind])
        else:
            self._set_kind(kind, on)
        self.changed()

    def do_cloud_kind_yes(self, kind: str) -> None:
        asked, self.asking, self.asked = self.asked, "", None
        if asked is None or self.busy:
            return self.changed()
        if asked == self._question([kind]):
            self._agree(asked)
            self._set_kind(kind, True)
        elif self._missing({kind}) and self._consent_key():
            self._ask(f"cloud_kind:{kind}", [kind], again=True)
        else:
            self._set_kind(kind, True)              # no address yet: connecting asks
        self.changed()

    def _set_kind(self, kind: str, on: bool) -> None:
        kinds = self._kinds_on()
        kinds = ({kind} if kind == EVERYTHING else kinds - {EVERYTHING} | {kind}) if on else kinds - {kind}
        if not self.connected:
            self.picked = kinds
            return
        self.busy = "Saving…"
        if kind == EVERYTHING and not on:
            return self.change("post", "/inference/cloud/everything", {"enabled": False}, self._local_again,
                               self._unsaved)
        kept = {name: self.settings[name] for name in ("provider", "base_url", "api_prefix", "model_id",
                                                       "credential_name")}
        uses = self._uses(kinds)
        if kind != EVERYTHING:
            uses["context_window"] = self.settings["context_window"]
        # Turning something off is saved without testing the provider, so a provider that
        # doesn't answer can never keep it on.
        self.change("post", "/inference/cloud", {**kept, **uses, **({} if on else {"only_off": True})},
                    self._saved, self._unsaved)

    def _local_again(self, data: dict) -> None:
        self.busy = ""
        self.settings = {**self.settings, "everything": False, "roles": [],
                         "restart_required": bool(data.get("restart_required"))}
        self._finish(data)
        if not data.get("restart_required"):
            self.look()

    def do_cloud_disconnect(self) -> None:
        self.asking, self.problem, self.busy = "", "", "Disconnecting…"
        old = [self.settings["credential_name"], origin(self.settings["base_url"])]

        def done(data: dict) -> None:
            self.busy, self.changing, self.picked = "", False, set()
            self._list_unused([*self._unused(), old])
            self._known(data)
            self._finish(data)
        self.change("delete", "/inference/cloud", {}, done, self._unsaved)
        self.changed()

    # --- keys no connection uses

    def _unused(self) -> list[list[str]]:
        return [row for row in self.ctx.setting(UNUSED_KEYS, []) or [] if isinstance(row, list) and len(row) == 2]

    def _list_unused(self, rows: list[list[str]]) -> None:
        self.ctx.save_setting(UNUSED_KEYS, rows)

    def do_cloud_drop_keys(self) -> None:
        self._drop_unused_keys()
        self.changed()

    def _drop_unused_keys(self) -> None:
        if self.settings is None or not self.keyring.ready:
            return
        used = self.settings["credential_name"] if self.connected else ""
        for row in self._unused():
            if row[0] == used:
                self._list_unused([r for r in self._unused() if r != row])
            elif not (self.staged and self.staged["name"] == row[0]):
                self._drop_key(row)

    def _drop_key(self, row: list[str]) -> None:
        def answer(status: int, data: Any) -> None:
            gone = 200 <= status < 300              # 204, with nothing in it
            if not gone:
                self.keyring.refused(status, spec.problem(status, data))
            self.key_left = not gone
            if gone:
                self._list_unused([r for r in self._unused() if r != row])
            self.changed()
        self.ctx.api.delete("/linux/secrets/key", {"kind": "cloud", "name": row[0], "base_url": row[1]}, answer)

    # --- drawing

    def blocks(self) -> tuple:
        if self.settings is None:
            if self.offline:
                return (unreachable("Cloud model", self.offline, "cloud_check"),)
            return (waiting("Checking your cloud model…"),)
        rows: list[Any] = []
        if self.connected:
            rows += self._connection()
        cards: tuple = (spec.Card(tuple(rows), key="cloud"),) if rows else ()
        if not self.connected or self.changing:
            cards += (*self.keyring.blocks(), spec.Card(tuple(self._form()), key="cloud-form"),
                      spec.More("More options", "cloud_more" in self.open, ("more", "cloud_more"),
                                (spec.Card((self._window_row(),), key="cloud-window"),)))
        if not self.changing:
            cards += (spec.Card(tuple(self._uses_rows()), key="cloud-uses"),)
        if not self.connected or self.changing:
            cards += (spec.Card(tuple(self._send_rows()), key="cloud-send"),)
        if self.key_left and self._unused():
            cards += (spec.Card((spec.Row("An old key is still saved", "Harbor couldn't remove it from this computer.",
                                          "warn", (button("Remove it", "cloud_drop_keys"),)),), key="cloud-old-key"),)
        lost = (spec.Note(self.offline, "warn"),) if self.offline else ()
        return lost + cards

    def _connection(self) -> list[Any]:
        if self.asking == "cloud_disconnect":
            return [confirm(f"Disconnect {self._name()}?", "Harbor goes back to the model on this computer and "
                            "removes the key it saved.", "Disconnect", "cloud_disconnect")]
        use = ("Waiting for Harbor to restart." if self.settings["restart_required"] else
               "Used for what you choose below." if self._kinds_on() else
               "Nothing uses it yet. Choose what it's for below.")
        controls: tuple = (button("Change", "cloud_change"), button("Disconnect", "ask", "cloud_disconnect"))
        if self.busy and not self.changing:
            controls = (spec.Spinner(self.busy),)
        elif self.changing:
            controls = ()
        rows: list[Any] = [spec.Row(f"Connected to {self._name()}", f"{self.settings['model_id']}. {use}",
                                    controls=controls)]
        if self.settings["restart_required"] and not self.busy:
            # restart_required: Everything as saved isn't what runs. Turned off, it still runs until then.
            after = until_restart(self._name()) if not self.settings["everything"] else \
                "The change starts after a restart."
            rows.append(spec.Row("Restart Harbor to finish", after, "warn",
                                 (button("Restart now", "cloud_restart", style="primary"),)))
        if self.problem and not self.changing:
            rows.append(spec.Note(self.problem, "bad"))
        return rows

    def _form(self) -> list[Any]:
        options = tuple((preset, row[0]) for preset, row in PROVIDERS.items())
        rows: list[Any] = [spec.Row("Provider", "Who runs the cloud model.", under=True, controls=(
            spec.Chips("Provider", options, self.preset, ("cloud_provider",), not self.busy),))]
        if self.preset == "gemini":
            rows.append(spec.Note(FREE_GEMINI, "warn"))
        elif self.preset == "openrouter":
            rows.append(spec.Note(OPENROUTER))
        else:
            rows.append(self._box("cloud_address", "Address", "https://api.example.com/v1",
                                  "Any provider that works like OpenAI's API."))
        where = self._where()
        kept = bool(where and self._kept_key(where[1]))
        rows += [
            self._box("cloud_key", "Key", "Saved. Type a new one to replace it." if kept else "Paste your key",
                      "Kept with your other passwords on this computer.", secret=True),
            self._box("cloud_model", "Model", "", "The model's exact name, as your provider writes it.")]
        return rows

    def _box(self, name: str, label: str, hint: str, help_text: str, secret: bool = False) -> spec.Field:
        return spec.Field(name, label, hint, secret=secret, submit=("cloud_connect",), reset=self.resets, wide=True,
                          show_label=True, help=help_text)

    def _window_row(self) -> spec.Row:
        kinds = self._kinds_on()
        now, most = self._window(kinds), ALL_WINDOW if EVERYTHING in kinds else ROLE_WINDOW
        return spec.Row("How much it reads at once", "Use your provider's limit for this model, or less.", controls=(
            spec.Stepper("How much it reads at once", f"{round(now * 0.75, -3):,.0f} words",
                         ("cloud_window", max(LEAST_WINDOW, now // 2)) if now > LEAST_WINDOW else None,
                         ("cloud_window", min(most, now * 2)) if now < most else None),))

    def _uses_rows(self) -> list[Any]:
        on = self._kinds_on()
        offered = [EVERYTHING] if EVERYTHING in on else list(KINDS)
        # Super Model needs a checker that decides what is private. Without one it would never be used.
        if self.settings.get("super_model_router") not in ("ready", "loading") and SUPER not in on:
            offered = [kind for kind in offered if kind != SUPER]
        rows: list[Any] = []
        for kind in offered:
            title, detail = KINDS[kind]
            if self.asking == f"cloud_kind:{kind}":
                rows += self._consent("cloud_kind_yes", kind)
                continue
            free = not self.busy and not (self.connected and self.settings["restart_required"])
            rows.append(spec.Row(title, detail, controls=(
                spec.Switch(f"Use the cloud model for {title}", kind in on, ("cloud_kind", kind), free, amber=True),),
                key=f"cloud:{kind}"))
        rows.append(spec.Note("Nothing stays only on this computer while this is on." if EVERYTHING in on else
                              "Harbor can't do what you leave off, because no model runs on this computer."
                              if self.alone else "What you leave off stays with the model on this computer."))
        return rows

    def _consent(self, *yes: Any) -> list[Any]:
        """Drawn from what was asked, so the words never change under the person's finger."""
        asked = self.asked or self._question([yes[-1]] if len(yes) > 1 else self._missing(self._kinds_on()))
        kinds, name, key = asked["kinds"], asked["name"], asked["key"]
        gemini = key.startswith("gemini|") or "|generativelanguage." in key
        title = f"Send {KINDS[kinds[0]][0].lower()} to {name}?" if len(kinds) == 1 else f"Send this work to {name}?"
        return [*((spec.Note(CHANGED, "warn"),) if self.asked_again else ()),
                confirm(title, consent_message(kinds, name, gemini), "Turn on", *yes, danger=False)]

    def _send_rows(self) -> list[Any]:
        if self.asking == "cloud_connect":
            return self._consent("cloud_connect_yes")
        rows: list[Any] = [spec.Text(f"What you ask goes to {self._name()} for the work you choose, with the "
                                     "conversation around it. Your provider may charge for it.", "footnote")]
        if self.busy:
            return [*rows, spec.Controls((spec.Spinner(self.busy),))]
        controls = [button("Test and save" if self.changing else "Connect", "cloud_connect", style="primary")]
        if self.changing:
            controls.append(button("Cancel", "cloud_keep"))
        if self.problem:
            rows.append(spec.Note(self.problem, "bad"))
        return [*rows, spec.Controls(tuple(controls))]
