"""Study's own model and its key. The key goes straight to this computer's password store: it is taken
from the box once, and never shown, kept here or written down."""
from __future__ import annotations

from typing import Any

from harbor_shell.logic import study

from ..settings import spec
from .part import Part

FIELD = "study_key"
GEMINI_FREE = ("On a free Gemini API key, outside the EEA, Switzerland and the UK, Google may use what Harbor "
               "sends, including other people's mail and messages, to improve its products, and people at Google "
               "may read it. Use a key from a project with billing turned on.")
AGE = ("Harbor is for people 18 and over. Each cloud provider also sets its own minimum age; "
       "for the Gemini API it is 18.")
BAD_KEY = "Harbor couldn't save that key. Check it has no spaces, then paste it again."
STORE_SILENT = "Harbor can't reach this computer's saved passwords right now. Try again in a moment."
SAVE = spec.Button("Save", ("key_save",), "primary")
STATES = {
    "locked": "Your saved passwords are locked. Unlock them in Settings, then come back to add a key.",
    "setup": "This computer has nowhere safe to keep a key yet. Set that up in Settings, then come back.",
}


def sends(provider: dict) -> str:
    gemini = provider["id"] == "gemini"
    name, terms = ("the Gemini API", "Google's") if gemini else (provider["label"], provider["label"] + "'s")
    return (f"The course page text, assignment titles and grades Study reads are sent to {name} to write your "
            f"study material, under {terms} terms.")


class Key(Part):
    def __init__(self, ctx: Any, home: Any):
        super().__init__(ctx, home)
        self.store: dict | None = None
        self.provider = self.model = self.problem = ""
        self.replacing = self.saving = False
        self.stored = ""                # whose key was just kept, until Study says it is ready
        self.reset = 0

    def forget(self) -> None:
        """What was typed goes, and the box is emptied too."""
        self.take(FIELD)
        self.reset += 1

    def opened(self) -> None:
        current = self.home.state["connector"] if self.home.state else study.connector(None)
        self.provider, self.model = current["provider"], current["model_id"]
        self.replacing, self.problem = False, ""
        self.do_key_check()

    def do_key_check(self) -> None:
        self.store = None

        def done(data: dict) -> None:
            self.store = data
        self.call("get", "/linux/secrets", None, done,
                  lambda status, data: done({"state": "unavailable", "detail": ""}))
        self.changed()

    # choosing

    def _providers(self) -> list[dict]:
        return self.home.state["connector"]["providers"] if self.home.state else []

    def _picked(self) -> dict | None:
        return study.by_id(self._providers(), self.provider) or next(iter(self._providers()), None)

    def _saved(self) -> bool:
        """The service says whether the provider in use has its key, not the other one."""
        now = self.home.state["connector"]
        return now["ready"] and now["source"] == "study" and now["provider"] == self.provider

    def do_key_provider(self, provider: str) -> None:
        """A key belongs to one provider, so what was typed for the other is forgotten."""
        self.provider, self.replacing, self.problem = provider, False, ""
        now = self.home.state["connector"]
        self.model = now["model_id"] if now["provider"] == provider else self._picked()["default_model"]
        self.forget()
        self.changed()

    def do_key_model(self, model: str) -> None:
        self.model = model
        self.changed()

    def do_key_replace(self) -> None:
        self.replacing = True
        self.changed()

    # saving

    def do_key_save(self) -> None:
        if self.saving:
            return
        picked, key = self._picked(), self.draft(FIELD).strip()
        if picked is None or not (key or self._saved() or self.stored == picked["id"]):
            self.problem = "Paste your key first."
            self.changed()
            return
        self.saving, self.problem = True, ""
        provider, model = picked["id"], self.model
        if not key:
            self._choose(provider, model)
            return
        self.forget()                   # sent once; a refusal means pasting it again

        def done(data: dict) -> None:
            self.forget()               # typed while the first was being saved
            self.stored = provider
            self._choose(provider, model)

        def failed(status: int, data: Any) -> None:
            self.saving = False
            said = study.cleaned(data.get("detail")) if isinstance(data, dict) else ""
            self.problem = (study.PROBLEMS["offline"] if status == 0 else
                            said if status in (409, 423) and " " in said else BAD_KEY)
            if status in (409, 423):
                self.do_key_check()
        self.call("post", "/linux/secrets/key", {"kind": "study", "provider": provider, "key": key}, done, failed)
        self.changed()

    def _choose(self, provider: str, model: str) -> None:
        def done(data: dict) -> None:
            self.saving = False
            self.home.load(after=self._settled)

        def failed(status: int, data: Any) -> None:
            self.saving, self.problem = False, study.problem(status, data)
        self.call("post", "/study/connector", {"provider": provider, "model_id": model}, done, failed)
        self.changed()

    def _settled(self) -> None:
        if not self.home.state["connector"]["ready"]:
            self.problem = "The key was saved, but Study can't use it yet. Check it and try again."
            return
        self.stored = ""
        if self.home.screen == "key":
            self.home.go_to("home")
            self.home.say("Study is ready.", "good")

    # what it shows

    def blocks(self) -> tuple[Any, ...]:
        found: list[Any] = [spec.Text("Study model", "title"),
                            spec.Text("Study uses its own cloud model. You bring the key.")]
        picked = self._picked()
        if picked is None:
            return (*found, spec.Empty("Harbor couldn't load the Study models", "Go back and open this again."))
        found.append(spec.Chips("Provider", tuple((p["id"], p["label"]) for p in self._providers()), picked["id"],
                                ("key_provider",), enabled=not self.saving))
        found += [spec.Note(sends(picked))]
        if picked["id"] == "gemini":
            found.append(spec.Note(GEMINI_FREE, "warn"))
        found.append(spec.Note(AGE))
        if len(picked["models"]) > 1:
            found.append(spec.Dropdown("Model", tuple((m["id"], m["label"]) for m in picked["models"]),
                                       self.model or picked["default_model"], ("key_model",),
                                       enabled=not self.saving))
        found += self._key_rows(picked)
        if self.problem:
            found.append(spec.Note(self.problem, "warn"))
        if self.saving:
            found.append(spec.Spinner("Saving…"))
        elif self._saved() and not self._typing():
            found.append(spec.Controls((SAVE,)))
        return tuple(found)

    def _can_type(self) -> bool:
        return bool(self.store) and self.store.get("state") == "ready"

    def _typing(self) -> bool:
        """Whether the box for a key is showing. Save is beside it then."""
        return self._can_type() and (self.replacing or not self._saved())

    def _key_rows(self, picked: dict) -> list[Any]:
        if self.store is None:
            return [spec.Spinner("Checking where your key is kept…")]
        found: list[Any] = []
        if self._saved():
            replace = (spec.Button("Replace key", ("key_replace",)),) if self._can_type() and not self.replacing \
                else ()
            found.append(spec.Card((spec.Row("Key saved", "Study is using it.", "good", replace, icon="key"),),
                                   key="saved"))
        if not self._can_type():
            return [*found, *self._store_problem()]
        if self._typing():
            box = spec.Field(FIELD, f"{picked['label']} key", picked["key_hint"] or "Paste your key", secret=True,
                             submit=("key_save",), reset=self.reset, wide=True)
            found.append(spec.Controls((box,) if self.saving else (box, SAVE)))
            if self.home.may_open(picked["key_url"]):
                found.append(spec.Controls((spec.Button("Get a key", ("open_link", picked["key_url"]), "link",
                                                        icon="open"),)))
        where = "an encrypted file on this computer" if self.store.get("backend") == "file" \
            else "this computer's keyring"
        found.append(spec.Note(f"Your key is kept in {where} and used for Study only."))
        return found

    def _store_problem(self) -> list[Any]:
        state = self.store.get("state")
        said = STATES.get(state) or study.cleaned(self.store.get("detail")) or STORE_SILENT
        settings = (spec.Button("Open Settings", ("go", "settings")),) if state in STATES else ()
        return [spec.Note(said, "warn"),
                spec.Controls((*settings, spec.Button("Check again", ("key_check",), icon="refresh")))]
