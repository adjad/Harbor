"""Settings › General: opening Harbor, its keys, its voice, the extra tabs, and About."""
from __future__ import annotations

from typing import Any

from . import spec
from .model import Part

# The shell's own settings (shell.json): card/card.py and card/app.py read these names.
TEXT_SIZE_KEY = "textSize"
TABS_KEY = "harbor.wildcardTabs"
IDEATE_KEY = "harbor.ideate.kind"

TEXT_SIZES = (("1.0", "Default"), ("1.15", "Large"), ("1.3", "Extra large"))
EXTRA_TABS = (("study", "Study"), ("meet", "Meet"), ("ideate", "Ideate"))
DEFAULT_TABS = ("meet", "study")
MOST_TABS = 2
IDEATE_KINDS = (("brainstorm", "Brainstorm"), ("refine", "Refine"), ("sketch", "Sketch"), ("write", "Write"))
REPLIES = (("afterVoice", "When I ask by voice"), ("always", "Always"), ("off", "Never"))
RATES = (("0.75", "75%"), ("0.9", "90%"), ("1.0", "Normal"), ("1.15", "115%"), ("1.3", "130%"), ("1.5", "150%"))

_SITE = "https://github.com/adjad/Harbor"
SUPPORT = f"{_SITE}/blob/main/SUPPORT.md"
REPORT = f"{_SITE}/issues/new/choose"
POLICIES = (("Privacy policy", "What Harbor keeps, what can leave this computer, and how to delete it.",
             f"{_SITE}/blob/main/PRIVACY.md"),
            ("Terms", "The terms for using Harbor.", f"{_SITE}/blob/main/TERMS.md"),
            ("Acknowledgements", "The open-source software in Harbor and its licences.",
             f"{_SITE}/blob/main/THIRD_PARTY_NOTICES.md"))


def chosen_tabs(saved: Any) -> tuple[str, ...]:
    """The extra tabs a person picked, at most two. An empty list is a choice; nothing saved
    means the two everyone starts with."""
    if not isinstance(saved, (list, tuple)):
        return DEFAULT_TABS
    known = dict(EXTRA_TABS)
    return tuple(dict.fromkeys(tab for tab in saved if tab in known))[:MOST_TABS]


def app_version() -> str:
    try:
        from harbor_shell import cli, paths
        found = cli.version(paths.layout())
    except Exception:  # noqa: BLE001 - an unreadable version is shown as unknown, never a crash
        return "Unknown"
    return "Unknown" if found == "unknown" else found


def _nearest(value: Any, choices: tuple[tuple[str, str], ...]) -> str:
    """The choice a saved number means, "" when it is none of them."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    return next((key for key, _ in choices if abs(float(key) - number) < 0.01), "")


class GeneralPart(Part):
    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.login = False
        self.text_size = 1.0
        self.hotkeys: list[dict] = []
        self.extension: dict = {}
        self.installing = False
        self.surface = ""
        self.tabs = DEFAULT_TABS
        self.tabs_note = ""
        self.ideate = "brainstorm"
        self.version = app_version()
        self.voice: dict | None = None          # None: this computer has no voice
        self.lock_unseen = ""                   # why Harbor can't stop speaking when the screen locks
        self.speaking = False
        self._samples = 0
        self._sampling = False                  # what is being read is the sample, not an answer
        ctx.events.on("speaking", self._spoke)

    def load(self) -> None:
        shell = self.ctx.shell
        self.problems.clear()
        self.tabs_note = ""
        self.login = shell.autostart()
        self.hotkeys = shell.hotkeys()
        self.extension = shell.extension()
        surface = shell.surface()
        self.surface = surface.get("sentence", "")
        self.text_size = self.ctx.setting(TEXT_SIZE_KEY, 1.0)
        self.tabs = chosen_tabs(self.ctx.setting(TABS_KEY))
        kind = self.ctx.setting(IDEATE_KEY)
        self.ideate = kind if kind in dict(IDEATE_KINDS) else "brainstorm"
        self.read("voice", "/voice/voices", self._got_voice, self._no_voice)
        self.changed()

    def leave(self) -> None:
        if self._sampling:
            self._stop_speaking()

    def blocks(self) -> tuple:
        return (spec.Card((*self._login_rows(), self._text_size_row(),
                           spec.Row("How Harbor opens", self.surface)), key="open"),
                spec.Group("Keys", (spec.Card((*self._key_rows(), *self._extension_rows()), key="keys"),)),
                *self._voice_group(),
                spec.Group("Tabs", (spec.Card(self._tab_rows(), key="tabs"),)),
                spec.Group("About Harbor", self._about()))

    # --- opening ----------------------------------------------------------------------------

    def _login_rows(self) -> tuple:
        return (spec.Row("Open Harbor when you log in", "So it's ready whenever you start this computer.",
                         controls=(spec.Switch("Open Harbor when you log in", self.login, ("general_login",)),)),
                *self.note("login"))

    def do_general_login(self, on: bool) -> None:
        self.problems.pop("login", None)
        if problem := self.ctx.shell.set_autostart(on):
            self.problems["login"] = problem
        else:
            self.login = on
        self.changed()

    def _text_size_row(self) -> spec.Row:
        return spec.Row("Text size", "Makes all the text in Harbor larger.", under=True, controls=(
            spec.Chips("Text size", TEXT_SIZES, _nearest(self.text_size, TEXT_SIZES) or "1.0",
                       ("general_text_size",)),))

    def do_general_text_size(self, size: str) -> None:
        self.text_size = float(size)
        self.ctx.save_setting(TEXT_SIZE_KEY, self.text_size)
        self.changed()

    # --- keys -------------------------------------------------------------------------------

    def _key_rows(self) -> tuple:
        return tuple(self._key_row(key) for key in self.hotkeys)

    def _key_row(self, key: dict) -> spec.Row:
        state, keys = key.get("state"), tuple(k for k in str(key.get("keys") or "").split("+") if k)
        detail = str(key.get("detail") or "")
        if state == "failed":
            detail = f"These keys didn't work. {detail}".strip()
        elif state == "manual" and not detail:
            detail = "Set these keys in your desktop's keyboard settings."
        elif state == "off" and not detail:
            detail = "No keys yet."
        controls = (spec.Keys(keys),) if keys and state != "off" else ()
        if state == "manual" and key.get("detail"):
            controls += (spec.Button("Copy", ("general_copy_key", key["id"]), hint="Copy this line"),)
        change = spec.Button("Choose keys" if state == "off" else "Change", ("general_key", key["id"]),
                             hint=f"Choose the keys for {key['label']}")
        return spec.Row(key["label"], detail, tone="bad" if state == "failed" else "muted",
                        controls=(*controls, change), key=f"key-{key['id']}")

    def do_general_key(self, action: str) -> None:
        self.ctx.shell.set_hotkey(action, self._new_key)

    def _new_key(self, row: dict) -> None:
        self.hotkeys = [row if row.get("id") == key["id"] else key for key in self.hotkeys]
        self.changed()

    def do_general_copy_key(self, action: str) -> None:
        for key in self.hotkeys:
            if key["id"] == action:
                self.ctx.copy(str(key.get("detail") or ""))
                self.ctx.notice("Copied.")

    def _extension_rows(self) -> tuple:
        state = self.extension
        if not state.get("offered"):
            return ()
        ready = state.get("installed") and state.get("enabled")
        button = spec.Button("Turn on" if state.get("installed") else "Install", ("general_extension",))
        remove = (spec.Button("Remove", ("general_extension_remove",)),) if state.get("installed") else ()
        if self.installing:
            detail, controls = "Installing…", (spec.Spinner("Installing"),)
        elif state.get("needs_logout"):
            detail, controls = "Installed. Log out and back in to start using it.", remove
        elif ready:
            detail, controls = "On. Harbor opens at the top of your screen, over your other windows.", remove
        else:
            detail = "Lets Harbor open at the top of your screen, over your other windows."
            controls = (button, *remove)
        return (spec.Row("GNOME extension", detail, controls=controls), *self.note("extension"))

    def do_general_extension(self) -> None:
        if self.installing:
            return
        self.installing = True
        self.problems.pop("extension", None)
        self.changed()
        self.ctx.shell.install_extension(self._installed)

    def do_general_extension_remove(self) -> None:
        """Turns it off and deletes it from the home folder. No logging out: Harbor opens in its own window
        straight away, and the line saying how it opens is read again once GNOME has let go of it."""
        if self.installing:
            return
        self.problems.pop("extension", None)
        problem = self.ctx.shell.remove_extension()
        if problem:
            self.problems["extension"] = problem
        self.extension = self.ctx.shell.extension()
        self.changed()
        self.ctx.after(1.0, self._reread_surface)

    def _reread_surface(self) -> None:
        self.surface = self.ctx.shell.surface().get("sentence", "")
        self.changed()

    def _installed(self, problem: str) -> None:
        self.installing = False
        if problem:
            self.problems["extension"] = problem
        self.extension = self.ctx.shell.extension()
        self.surface = self.ctx.shell.surface().get("sentence", "")
        self.changed()

    # --- voice ------------------------------------------------------------------------------

    def _got_voice(self, data: dict) -> None:
        self.voice = data if isinstance(data.get("voices"), list) else None
        # Only /voice/voices says it, and only while Harbor can't see the lock screen. Saving a
        # choice answers without it, so it is kept apart and not dropped by that answer.
        lock = data.get("lock")
        self.lock_unseen = lock if self.voice is not None and isinstance(lock, str) and lock.strip() else ""

    def _no_voice(self, status: int, _says: str) -> None:
        if status:                              # it answered: there is no voice here
            self.voice, self.lock_unseen = None, ""

    def _installed_voices(self) -> list[dict]:
        return [v for v in self.voice["voices"] if v.get("installed") and v.get("id") and v.get("name")]

    def _voice_options(self, voices: list[dict]) -> tuple[tuple[str, str], ...]:
        names = [v["name"] for v in voices]

        def label(voice: dict) -> str:
            region = str(voice.get("language") or "").replace("_", "-").partition("-")[2]
            return f"{voice['name']} · {region.upper()}" if names.count(voice["name"]) > 1 and region \
                else voice["name"]
        using = next((v["name"] for v in voices if v["id"] == self.voice.get("using")), "")
        automatic = f"Automatic · {using}" if using and self._voice("voice") == "auto" else "Automatic"
        return (("auto", automatic), ("system", "This computer's own voice"),
                *((v["id"], label(v)) for v in voices))

    def _voice(self, name: str) -> Any:
        return self.wanted("voice", {}).get(name, self.voice.get(name))

    def _voice_group(self) -> tuple:
        if self.voice is None:
            return ()
        lock = (spec.Note(self.lock_unseen),) if self.lock_unseen else ()
        voices = self._installed_voices()
        replies = spec.Row("Read answers aloud", under=True, controls=(
            spec.Chips("Read answers aloud", REPLIES, str(self._voice("replies")), ("general_replies",)),))
        if not voices and self.voice.get("using") != "system":
            rows = (spec.Row("Voice", "No voice is on this computer yet.",
                             controls=(spec.Button("Get voices", ("general_get_voices",)),)), *lock)
            return (spec.Group("Voice", (spec.Card(rows, key="voice"),)),)
        hear = spec.Button("Stop" if self.speaking else "Hear it", ("general_sample",),
                           hint="Stop the sample" if self.speaking else "Hear this voice")
        options = self._voice_options(voices)
        chosen = str(self._voice("voice"))
        rate = spec.Chips("Speaking speed", RATES, _nearest(self._voice("rate"), RATES), ("general_rate",))
        rows = (replies,
                spec.Row("Voice", "Speech is made on this computer.", controls=(
                    spec.Dropdown("Voice", options, chosen if chosen in dict(options) else "auto",
                                  ("general_voice",)), hear)),
                spec.Row("Speaking speed", controls=(rate,), under=True), *lock, *self.note("voice"))
        return (spec.Group("Voice", (spec.Card(rows, key="voice"),)),)

    def _set_voice(self, **changed: Any) -> None:
        # Every choice goes together, so a later one never carries an earlier one back.
        pending = {**self.wanted("voice", {}), **changed}
        self.change("voice", pending, "post", "/voice/settings", pending, self._voice_saved)

    def _voice_saved(self, data: dict) -> None:
        if isinstance(data.get("voices"), list):
            self.voice = data
        else:
            self.voice = {**self.voice, **self.wanted("voice", {}),
                          **{k: data[k] for k in ("voice", "using", "rate", "replies") if k in data}}

    def do_general_replies(self, when: str) -> None:
        self._set_voice(replies=when)
        if when == "off" and self.speaking:
            self._stop_speaking()

    def do_general_voice(self, voice: str) -> None:
        if self.speaking:
            self._stop_speaking()
        self._set_voice(voice=voice)

    def do_general_rate(self, rate: str) -> None:
        self._set_voice(rate=float(rate))

    def do_general_sample(self) -> None:
        if self.speaking:
            self._stop_speaking()
            return
        self.speaking = self._sampling = True
        self._samples += 1
        sample = self._samples
        self.problems.pop("voice", None)
        self.changed()

        def failed(says: str) -> None:
            if sample == self._samples:
                self.speaking = self._sampling = False
                self.problems["voice"] = says
        self.post("/voice/sample", {"voice": self._voice("voice")}, None, failed)

    def _stop_speaking(self) -> None:
        self._samples += 1
        self.speaking = self._sampling = False
        self.post("/voice/speak/stop", {}, None, lambda _says: None)
        self.changed()

    def _spoke(self, event: dict) -> None:
        self.speaking = event.get("speaking") is not None
        self._sampling = self._sampling and self.speaking
        self.changed()

    def do_general_get_voices(self) -> None:
        self.ctx.open("setup", step="extras")

    # --- tabs -------------------------------------------------------------------------------

    def _tab_rows(self) -> tuple:
        names = [name for tab, name in EXTRA_TABS if tab in self.tabs]
        state = f"{' and '.join(names)} {'are' if len(names) > 1 else 'is'} on." if names else "None added yet."
        rows = [spec.Row("Extra tabs", f"Add up to {MOST_TABS} next to Ask, Brief and Day. {state}", under=True,
                         controls=(spec.Toggles("Extra tabs", EXTRA_TABS, self.tabs, ("general_tab",)),))]
        if self.tabs_note:
            rows.append(spec.Note(self.tabs_note, "warn"))
        if "ideate" in self.tabs:
            chips = spec.Chips("Ideate starts in", IDEATE_KINDS, self.ideate, ("general_ideate",))
            rows.append(spec.Row("Ideate starts in", "You can switch in the tab at any time.", under=True,
                                 controls=(chips,)))
        return tuple(rows)

    def do_general_tab(self, tab: str) -> None:
        self.tabs_note = ""
        if tab in self.tabs:
            self.tabs = tuple(t for t in self.tabs if t != tab)
        elif len(self.tabs) < MOST_TABS:
            self.tabs += (tab,)
        else:
            self.tabs_note = f"Remove one to add {dict(EXTRA_TABS)[tab]}."
            self.changed()
            return
        self.ctx.save_setting(TABS_KEY, list(self.tabs))
        self.changed()

    def do_general_ideate(self, kind: str) -> None:
        self.ideate = kind
        self.ctx.save_setting(IDEATE_KEY, kind)
        self.changed()

    # --- about ------------------------------------------------------------------------------

    def _about(self) -> tuple:
        policies = tuple(spec.Row(title, detail, controls=(spec.Button("Open", ("open_link", url),
                                                                       hint=f"Open {title}"),))
                         for title, detail, url in POLICIES)
        return (spec.Card((
            spec.Row("Version", self.version),
            spec.Row("Get help", "Questions, known problems and how to reach us.",
                     controls=(spec.Button("Open", ("open_link", SUPPORT), hint="Open help"),)),
            spec.Row("Report a problem", "Opens a web page. You choose what to write and attach.",
                     controls=(spec.Button("Open", ("open_link", REPORT), hint="Report a problem"),)),
            ), key="about"),
            spec.More("Privacy policy, terms and licences", "general_policies" in self.open,
                      ("more", "general_policies"), (spec.Card(policies, key="policies"),)))
