"""Settings › Models: the model on this computer, another app's model, and the cloud one.

First-run setup uses `LocalModelPart` on its own. `local` says whether this computer can run a
model at all; when it can't, setup goes on to the cloud part.
"""
from __future__ import annotations

import re
from typing import Any, Callable
from urllib.parse import quote

from . import spec
from .accounts import Part, button, confirm, unreachable, waiting
from .cloud import EVERYTHING, PROVIDERS, CloudPart
from .extras import size_words

AUTO = "auto"
LOOKS = 4                                   # after a press, before its effect shows in the answers
MOVING = ("waiting", "downloading", "checking")
RETRYING = "The connection dropped. Trying again…"
TESTED = {"ok": "Works", "failed": "Didn't pass its test", "untested": "Not tested yet"}


def gigabytes(size: float) -> str:
    return size_words(size * 1000)


def pace(tokens: float) -> str:
    """A speed in words: a word is about three quarters of a token."""
    words = max(1, round(tokens * 0.75))
    return f"about {words} word{'' if words == 1 else 's'} a second"


def plain_error(text: str) -> str:
    """Without the raw part in brackets at its end."""
    return re.sub(r"\s*\(.*\)\s*\.?\s*$", "", text, flags=re.S).rstrip(" .") + "." if text else ""


def download_size(engine: dict, model: dict) -> float:
    """In GB, with the search model that comes along the first time."""
    search = engine["search_model"]
    return model["size_gb"] + (0 if search["installed"] else search["size_gb"])


def no_room(engine: dict, model: dict) -> str:
    """Why a download would be refused for lack of space, "" when there is room or it isn't known."""
    free, needed = engine.get("free_gb"), download_size(engine, model) + (engine.get("spare_gb") or 0)
    if free is None or needed <= free:
        return ""
    return f"It needs {gigabytes(needed)} of free space, and there is {gigabytes(free)}."


def _local_app_label(base_url: str) -> str:
    """Friendly label for the user's own local inference server."""
    url = (base_url or "").strip().lower()
    if ":11434" in url:
        return "Ollama"
    if ":1234" in url:
        return "LM Studio"
    if ":8080" in url:
        return "llama.cpp"
    return "local server"


def _cloud_provider_name(cloud: dict) -> str:
    label = str(cloud.get("provider_label") or "").strip()
    if label:
        return label
    provider = str(cloud.get("provider") or "")
    if provider in PROVIDERS:
        return PROVIDERS[provider][0]
    return "your cloud provider"


def engine_source_summary(local_engine: dict | None, local_app: dict | None,
                          cloud: dict | None) -> tuple[str, str, str] | None:
    """Plain-language (badge, detail, tone) separating Harbor's built-in engine (llama.cpp),
    the user's own local engine (Ollama / LM Studio / local server), and a cloud model. Pure."""
    cloud_on = bool(cloud) and bool(cloud.get("enabled"))
    cloud_all = cloud_on and bool(cloud.get("everything"))
    app_on = bool(local_app) and bool(local_app.get("enabled"))
    local_known = isinstance(local_engine, dict)
    local_possible = local_known and bool(local_engine.get("local"))
    active_model = next((m for m in (local_engine or {}).get("models", ()) if m.get("in_use")), None) \
        if local_possible else None

    if cloud_all:
        who = _cloud_provider_name(cloud)
        model_id = str(cloud.get("model_id") or "").strip()
        model_part = f" ({model_id})" if model_id else ""
        detail = f"Using cloud model from {who}{model_part} for all of Harbor's work — Harbor's built-in engine is not used."
        if cloud.get("restart_required"):
            detail += " Restart Harbor for this change to take effect."
        return ("Cloud model · active", detail, "plain")

    if app_on:
        app_label = _local_app_label(str(local_app.get("base_url") or ""))
        model_id = str(local_app.get("model_id") or "").strip()
        uses = [words for use, words in APP_USES if use in (local_app.get("roles") or ())]
        uses_text = ", ".join(uses) or "selected roles"
        what = f"{app_label}, {model_id}" if model_id else app_label
        if active_model is not None:
            detail = (f"Using your own engine ({what}) for {uses_text} — other local work uses Harbor's "
                      "built-in engine (llama.cpp).")
        else:
            detail = f"Using your own engine ({what}) for {uses_text}."
        return ("Your own engine · active", detail, "good")

    if local_possible and active_model is not None:
        label = str(active_model.get("label") or active_model.get("id") or "local model")
        if cloud_on:
            who = _cloud_provider_name(cloud)
            detail = (f"Using Harbor's built-in engine (llama.cpp, {label}) on this computer — "
                      f"{who} handles your selected cloud roles.")
        else:
            detail = (f"Using Harbor's built-in engine (llama.cpp, {label}) on this computer — "
                      "separate from any Ollama, LM Studio or local server you run.")
        return ("Built-in engine · active", detail, "good")

    if local_possible:
        if cloud_on:
            who = _cloud_provider_name(cloud)
            detail = (f"Using cloud model from {who}. Harbor's built-in engine (llama.cpp) has no "
                      "model downloaded yet.")
            return ("Cloud model · active", detail, "good")
        return ("Built-in engine · not ready",
                "Set to Harbor's built-in engine (llama.cpp), with no model downloaded yet.", "muted")

    if local_known and not local_possible:
        if cloud_on:
            who = _cloud_provider_name(cloud)
            model_id = str(cloud.get("model_id") or "").strip()
            model_part = f" ({model_id})" if model_id else ""
            return ("Cloud model · active",
                    f"Using cloud model from {who}{model_part}. This computer can't run Harbor's built-in engine.",
                    "good")
        return ("No engine active",
                "This computer can't run Harbor's built-in engine. Connect your own local server or a cloud provider below.",
                "warn")

    return None


class LocalModelPart(Part):
    """GET /engine/linux, and the changes that answer with the same body."""

    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.engine: dict | None = None
        self.offline, self.problem = "", ""
        self.busy = ""                              # what is being done, in words
        self.target = ""                            # the model or device the press was about
        self.looks = 0

    def load(self) -> None:
        super().load()
        self.look()

    def look(self) -> None:
        self.looks = max(0, self.looks - 1)
        self.read("/engine/linux", self._known, self._unknown)

    def _unknown(self, why: str, _status: int) -> None:
        self.offline = why

    def _known(self, data: dict) -> None:
        was_moving = bool(self._moving())
        self.offline, self.engine = "", data
        if was_moving and not self._moving():
            self.looks = LOOKS                      # the speed test starts a moment after the last byte

    @property
    def local(self) -> bool:
        """This computer can run a model. True until the service says otherwise."""
        return self.engine is None or self.engine["local"]

    @property
    def ready(self) -> bool:
        return bool(self.engine) and any(model["in_use"] for model in self.engine["models"])

    def _moving(self) -> list[dict]:
        return [job for job in (self.engine or {}).get("downloads", ()) if job["state"] in MOVING]

    def schedule(self) -> None:
        if self.looks or self._moving() or (self.engine and self.engine["device"]["state"] == "testing"):
            self.later(1.5)

    # --- pressing things

    def _do(self, words: str, target: str, method: str, path: str, body: dict | None) -> None:
        if self.busy:
            return
        self.busy, self.target, self.problem, self.asking = words, target, "", ""

        def done(data: dict) -> None:
            self.busy, self.looks = "", LOOKS
            self._known(data)

        def failed(why: str) -> None:
            self.busy, self.problem = "", why
        self.change(method, f"/engine/linux/{path}", body, done, failed)
        self.changed()

    def do_model_check(self) -> None:
        self.offline = self.problem = ""
        self.look()
        self.changed()

    def do_model_use(self, model: str) -> None:
        self._do("Switching…", model, "post", "choice", {"model": model})

    def do_model_device(self, device: str) -> None:
        self._do("Switching…", "device", "post", "choice", {"device": device})

    def do_model_get(self, model: str) -> None:
        self._do("Starting…", model, "post", "download", {"model": model})

    def do_model_stop(self, job: str) -> None:
        self._do("Stopping…", job, "post", "download/stop", {"id": job})

    def do_model_test(self) -> None:
        self._do("Starting…", "test", "post", "test", {})

    def do_model_remove(self, model: str) -> None:
        self._do("Removing…", model, "delete", f"models/{quote(model, safe='')}", {})

    # --- drawing

    def blocks(self) -> tuple:
        if self.engine is None:
            if self.offline:
                return (unreachable("The model on this computer", self.offline, "model_check"),)
            return (waiting("Checking the model on this computer…"),)
        if not self.engine["local"]:
            rows: list[Any] = [spec.Row("This computer can't run a model", self.engine["no_local_reason"], "warn")]
        else:
            rows = [self._head(), *self._models(), *self._device()]
        if self.problem:
            rows.append(spec.Note(self.problem, "bad"))
        if self.offline:
            rows.append(spec.Note(self.offline, "warn"))
        more = (self._more(),) if self.engine["local"] and self.ready else ()
        return (spec.Card(tuple(rows), key="model"), *more)

    def _spinner(self, target: str) -> spec.Spinner | None:
        return spec.Spinner(self.busy) if self.busy and self.target == target else None

    def _head(self) -> spec.Row:
        title = "Harbor's built-in engine (llama.cpp)"
        if self.ready:
            return spec.Row(title, "What you ask it stays on this computer.")
        return spec.Row(title, "None yet. Download one to keep what you ask on this computer.")

    def _models(self) -> list[Any]:
        """The recommended one first, then the others that fit. One already here is always
        listed, so it can be removed."""
        listed = [model for model in self.engine["models"] if model["fits"] or model["installed"]]
        jobs = {job["id"]: job for job in self.engine["downloads"]}
        rows = []
        for model in sorted(listed, key=lambda model: not model["recommended"]):
            rows += self._model(model, jobs.get(model["id"]))
        return rows

    def _model(self, model: dict, job: dict | None) -> list[Any]:
        name, key = model["id"], f"model:{model['id']}"
        if self.asking == f"model_remove:{name}":
            return [confirm(f"Remove {model['label']}?", f"This frees {gigabytes(model['size_gb'])}. You can download "
                            "it again later.", "Remove", "model_remove", name)]
        if job and job["state"] in MOVING:
            return [self._getting(model, job, key)]
        about = ["Best for this computer"] if model["recommended"] else []
        if not model["fits"]:
            about.append("Too big for this computer")
        short = "" if model["installed"] else no_room(self.engine, model)
        detail = ". ".join([*about, gigabytes(model["size_gb"]), *([short] if short else [])])
        rows: list[Any] = [spec.Row(model["label"], detail, "warn" if short else "muted", self._controls(model),
                                    key=key)]
        if job and job["state"] == "failed" and not model["installed"]:
            rows.append(spec.Note(plain_error(job["error"]) or "The download didn't finish. Try again.", "bad"))
        return rows

    def _controls(self, model: dict) -> tuple:
        name, free = model["id"], not self.busy
        if spinner := self._spinner(name):
            return (spinner,)
        if not model["installed"]:
            return (button("Download", "model_get", name, style="primary" if model["recommended"] else "pill",
                           enabled=free),)
        use = spec.Text("In use", "footnote", "good") if model["in_use"] else \
            button("Use this", "model_use", name, enabled=free and model["fits"])
        return (use, button(f"Remove {model['label']}", "ask", f"model_remove:{name}", style="icon", icon="trash",
                            enabled=free))

    def _getting(self, model: dict, job: dict, key: str) -> spec.Row:
        done, total = job["done_bytes"], job["total_bytes"]
        detail = f"{size_words(done / 1e6)} of {size_words(total / 1e6)}"
        if job["state"] == "waiting":
            detail = "Waiting for another download."
        elif job["state"] == "checking":
            detail = "Checking the files…"
        elif job.get("retrying"):
            detail = f"{RETRYING} {detail} so far."
        fraction = done / total if total and job["state"] == "downloading" else None
        label = f"{int(fraction * 100)}%" if fraction is not None else "Working"
        return spec.Row(model["label"], detail, key=key, controls=(
            spec.Progress(fraction, label),
            self._spinner(job["id"]) or button("Stop", "model_stop", job["id"], enabled=not self.busy)))

    def _device(self) -> list[Any]:
        device = self.engine["device"]
        if not self.ready:
            return []
        state, speed = device["state"], device["tokens_per_second"]
        test = self._spinner("test") or button("Test" if state == "untested" else "Test again", "model_test",
                                               enabled=not self.busy)
        if state == "testing":
            words, tone, test = "Testing how fast it is…", "muted", spec.Spinner("Testing")
        elif state == "failed":
            words, tone = plain_error(device["detail"]) or "It didn't pass its test.", "bad"
        elif speed:
            words, tone = f"Writes {pace(speed)}.", "warn" if state == "slow" else "muted"
        else:
            words, tone = "Not tested yet.", "muted"
        rows: list[Any] = [spec.Row(f"Runs on {device['name']}", words, tone, (test,), key="device")]
        if device["recommend"] == "cloud" and device["why"]:
            rows.append(spec.Note(device["why"], "warn"))
        elif device["detail"] and state != "failed":
            rows.append(spec.Note(device["detail"]))
        return rows

    def _more(self) -> spec.More:
        devices, chosen = self.engine["devices"], self.engine["choice"]["device"]
        options = ((AUTO, "Automatic"), *((d["key"], d["label"]) for d in devices))
        control = self._spinner("device") or spec.Dropdown("Run the model on", options, chosen, ("model_device",),
                                                           not self.busy)
        rows: list[Any] = [spec.Row("Run the model on", "Automatic picks the fastest one that works.",
                                    controls=(control,))]
        for device in devices:
            speed = device["tokens_per_second"]
            words = plain_error(device["detail"]) if device["state"] == "failed" and device["detail"] else \
                TESTED[device["state"]] + (f", {pace(speed)}." if speed else ".")
            rows.append(spec.Row(device["label"], words, "warn" if device["state"] == "failed" else "muted",
                                 key=f"device:{device['key']}"))
        if self.engine["no_device_reason"]:
            rows.append(spec.Note(self.engine["no_device_reason"]))
        return spec.More("More options", "model_more" in self.open, ("more", "model_more"),
                         (spec.Card(tuple(rows), key="devices"),))


# --- a model in another app on this computer -----------------------------------------------------

APPS = (("ollama", "Ollama", "http://127.0.0.1:11434"), ("lmstudio", "LM Studio", "http://127.0.0.1:1234"),
        ("llamacpp", "llama.cpp", "http://127.0.0.1:8080"), ("other", "Another app", ""))
APP_USES = (("reasoning", "Reasoning"), ("agent", "Harbor's tools"), ("coding", "Coding"))
APP_WINDOW = 16_384


class LocalAppPart(Part):
    """Ollama, LM Studio and the like. The service tests the model before it saves anything."""

    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.settings: dict | None = None           # GET /inference/local-provider; None when not known
        self.app = "ollama"
        self.models: list[str] = []
        self.model = ""
        self.uses: tuple[str, ...] = ("reasoning",)
        self.busy, self.problem = "", ""
        self.resets = 0
        self.saved: Callable[[], None] = lambda: None

    def load(self) -> None:
        super().load()
        self.look()

    def look(self) -> None:
        self.read("/inference/local-provider", self._known, lambda _why, _status: None)

    def _known(self, data: dict) -> None:
        self.settings = data

    def _address(self) -> str:
        return self.draft("local_address").strip().rstrip("/") or \
            next(address for app, _, address in APPS if app == self.app)

    def _where(self) -> dict:
        address = self._address().removesuffix("/v1")
        return {"base_url": address if "://" in address else f"http://{address}", "api_prefix": "/v1"}

    def do_local_app(self, app: str) -> None:
        self.app, self.models, self.model, self.problem = app, [], "", ""
        self.take("local_address")
        self.resets += 1
        self.changed()

    def do_local_model(self, model: str) -> None:
        self.model = model
        self.changed()

    def do_local_use(self, uses: tuple[str, ...]) -> None:
        self.uses = tuple(uses)
        self.changed()

    def _do(self, words: str, method: str, path: str, body: dict | None, done: Callable[[dict], None]) -> None:
        self.busy, self.problem, self.asking = words, "", ""

        def finish(data: dict) -> None:
            self.busy = ""
            done(data)

        def failed(why: str) -> None:
            self.busy, self.problem = "", why
        self.change(method, path, body, finish, failed)
        self.changed()

    def do_local_find(self) -> None:
        if self.busy:
            return
        if not self._address():
            self.problem = "Type the app's address, like http://127.0.0.1:5000."
            return self.changed()
        app = self.app

        def found(data: dict) -> None:
            if self.app != app:
                return
            self.models = data.get("models") or []
            self.model = self.models[0] if self.models else ""
            if not self.models:
                self.problem = "That app has no model yet. Add one in the app, then look again."
        self._do("Looking…", "post", "/inference/local-provider/probe", self._where(), found)

    def do_local_connect(self) -> None:
        if not self.uses:
            self.problem = "Choose what to use it for."
            return self.changed()
        body = {**self._where(), "model_id": self.model, "context_window": APP_WINDOW, "roles": list(self.uses)}
        self._do("Testing the model…", "post", "/inference/local-provider", body, self._changed_over)

    def do_local_disconnect(self) -> None:
        self._do("Disconnecting…", "delete", "/inference/local-provider", {}, self._changed_over)

    def _changed_over(self, data: dict) -> None:
        self.models, self.model = [], ""
        self._known(data)
        self.saved()

    def blocks(self) -> tuple:
        if self.settings is None:
            return ()
        if self.settings["enabled"]:
            return (spec.Card(tuple(self._connected()), key="local-app"),)
        name = "local_more"
        return (spec.More("Use your own engine (Ollama, LM Studio, llama.cpp)", name in self.open, ("more", name),
                          (spec.Card(tuple(self._form()), key="local-app"),)),)

    def _connected(self) -> list[Any]:
        if self.asking == "local_disconnect":
            return [confirm("Disconnect this app?", "Harbor goes back to its own model. The other app and its models "
                            "stay as they are.", "Disconnect", "local_disconnect")]
        uses = [words for use, words in APP_USES if use in self.settings["roles"]]
        control = spec.Spinner(self.busy) if self.busy else button("Disconnect", "ask", "local_disconnect")
        rows: list[Any] = [
            spec.Row("A model from another app", f"{self.settings['model_id']}. Used for "
                     f"{', '.join(uses) or 'nothing yet'}.", controls=(control,)),
            spec.Note("Overrides Harbor's built-in engine for the roles above."),
        ]
        return [*rows, spec.Note(self.problem, "bad")] if self.problem else rows

    def _form(self) -> list[Any]:
        free = not self.busy
        address = next(address for app, _, address in APPS if app == self.app)
        rows: list[Any] = [
            spec.Row("App", "Open it first, with a model loaded.", under=True, controls=(
                spec.Chips("App", tuple((app, words) for app, words, _ in APPS), self.app, ("local_app",), free),)),
            spec.Controls((
                spec.Field("local_address", "Address", address or "http://127.0.0.1:5000", submit=("local_find",),
                           reset=self.resets, wide=True),
                button("Look again" if self.models else "Find models", "local_find", enabled=free)))]
        if self.models:
            rows += [spec.Row("Model", controls=(spec.Dropdown("Model", tuple((m, m) for m in self.models), self.model,
                                                               ("local_model",), free),)),
                     spec.Row("Use it for", under=True, controls=(
                         spec.Toggles("Use it for", APP_USES, self.uses, ("local_use",), free),)),
                     spec.Note("With Harbor's tools or Coding on, what the tools find goes to this app. That can "
                               "include mail, messages, notes and files. Connect only an app you trust.")]
        if self.busy:
            rows.append(spec.Controls((spec.Spinner(self.busy),)))
        elif self.models:
            rows.append(spec.Controls((button("Test and connect", "local_connect", style="primary"),)))
        return [*rows, spec.Note(self.problem, "bad")] if self.problem else rows


class ModelsPart(Part):
    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.local = self.adopt(LocalModelPart(ctx))
        self.app = self.adopt(LocalAppPart(ctx))
        self.cloud = self.adopt(CloudPart(ctx))
        self.cloud.saved = self.app.look        # each can take work from the other
        self.app.saved = self.cloud.look

    def _cloud_blocks(self) -> tuple:
        """Behind its title while this computer can run a model and no provider is connected."""
        if self.cloud.connected or not self.local.local:
            return self.cloud.blocks()
        name = "cloud_form"
        return (spec.More("Use a cloud provider", name in self.open, ("more", name), self.cloud.blocks()),)

    def changed(self) -> None:
        if not self.local.local and not self.cloud.alone:
            self.cloud.alone = True
            self.cloud.prefer(EVERYTHING)           # it has to do all the work; still asked about
        super().changed()

    def blocks(self) -> tuple:
        summary = engine_source_summary(self.local.engine, self.app.settings, self.cloud.settings)
        source = (spec.Card((spec.Row("Active engine", summary[1], summary[2],
                                      controls=(spec.Text(summary[0], "footnote", summary[2]),),
                                      key="engine-source"),), key="engine-source"),) if summary else ()
        note = (spec.Note("The cloud model does all of Harbor's work now, so these aren't used."),) \
            if self.cloud.everything else ()
        return (*source,
                spec.Group("On this computer", (*note, *self.local.blocks(), *self.app.blocks())),
                spec.Group("In the cloud", self._cloud_blocks()))
