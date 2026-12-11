"""First-run setup: seven short steps from the first launch to the first answer.

IMPORTANT:
- Continue always works. A missing network, a download under way or a service that is
  still starting never holds a person back; the step says what is missing and goes on
  by itself when it can.
- Every move is saved, so setup opens again where it stopped. "Not now" closes it, and
  Settings opens it with `ctx.open("setup", step="accounts")` or `start_over=True`.
- The model's download belongs to `Brain` and is followed on every step.
"""
from __future__ import annotations

from typing import Any, Callable

from harbor_shell.pages.settings import spec

from .about_you import AboutYou
from .steps import PRIVACY, Brain, Computer, FirstQuestion, Outbox, TabChoice

# The order and the names are service/setup/progress.py's STEPS.
STEPS = (("model", "Model"), ("computer", "This computer"), ("accounts", "Accounts"), ("about", "About you"),
         ("tabs", "Tabs"), ("howto", "How to use"), ("extras", "Extras"))
NAMES = tuple(name for name, _ in STEPS)
HEADINGS = {
    "model": ("Welcome to Harbor",
              "To answer you, Harbor needs a model on this computer or a cloud provider."),
    "computer": ("This computer", "How Harbor opens here, and what it can reach."),
    "accounts": ("Accounts", "All of this is optional. You can add accounts later in Settings."),
    "tabs": ("Pick your tabs", "Ask, Brief and Day are always there. Add up to two more."),
    "howto": ("How to use Harbor", "Open it, ask, and carry on with your day."),
    "extras": ("Voice and extras", "Optional downloads. You can get them later in Settings."),
}
HOLD = "setup"
OTHER_MODELS = "setup_models"
RETRY = 3


def _accounts(ctx):
    from harbor_shell.pages.settings.accounts import AccountsPart
    return AccountsPart(ctx)


def _extras(ctx):
    from harbor_shell.pages.settings.extras import ExtrasPart
    return ExtrasPart(ctx)


def _cloud(ctx):
    from harbor_shell.pages.settings.cloud import CloudPart
    return CloudPart(ctx)


def _local(ctx):
    from harbor_shell.pages.settings.models import LocalModelPart
    return LocalModelPart(ctx)


Maker = Callable[[Any], spec.Model]


FINISHED_KEY = "setupFinished"


class SetupModel(spec.Model):
    def __init__(self, ctx: Any, *, accounts: Maker = _accounts, extras: Maker = _extras, cloud: Maker = _cloud,
                 local: Maker = _local):
        super().__init__(ctx)
        self._makers = {"accounts": accounts, "extras": extras, "cloud": cloud, "local": local}
        self._made: dict[str, spec.Model] = {}
        self._loaded: set[str] = set()          # parts of the step on screen that were told to load
        self.step = "model"
        self.done: set[str] = set()
        self.finished = False
        self.known = False                      # where setup stopped, or that it can't be read yet
        self._read_progress = False
        self._args: Any = None                  # the `open` already followed
        self._moved = False                     # the person chose a step: a late answer doesn't
        self._shown = False
        self._checking = False
        self.outbox = Outbox(ctx, self.changed)
        self.brain = self.adopt(Brain(ctx))
        self.brain.on_change(self._brain_changed)
        self.computer = self.adopt(Computer(ctx))
        self.about = self.adopt(AboutYou(ctx))
        self.tabs = self.adopt(TabChoice(ctx))
        self.question = self.adopt(FirstQuestion(ctx, self.brain, self.computer))
        ctx.on_show(self._on_show)
        ctx.on_hide(self._on_hide)
        ctx.events.on("was_reset", lambda _data: self._was_reset())

    def _was_reset(self) -> None:
        """Setup starts over, and nothing the person gave before the reset is saved again."""
        self._leave_step()
        self.question.forget()
        self.brain.chosen = ""
        self.parts = [part for part in self.parts if part not in self._made.values()]
        self._made.clear()
        self.drafts.clear()
        self.open.clear()
        self.asking = ""
        self.outbox.drop()
        self.outbox = Outbox(self.ctx, self.changed)
        self.about.forget()
        self.step, self.done, self.finished = "model", set(), False
        self.known = self._moved = self._read_progress = False
        if self._shown:
            self.brain.refresh()
            self._get_progress()
        self.changed()

    # --- showing and hiding -------------------------------------------------------------------

    def _on_show(self) -> None:
        self._shown = True
        # Signing in or copying a command happens in another window.
        self.ctx.hold(HOLD)
        self.brain.load()
        self.outbox.flush()
        if not self._follow_args() and self.known:
            self._load_step()
        if not self._read_progress:
            self._get_progress()
        self.changed()

    def _follow_args(self) -> bool:
        """Go where `ctx.open("setup", step=…)` asked, once: closing and opening the card
        again keeps the person's place. Setup that was finished stays finished."""
        args, before = self.ctx.args, self._args
        self._args = args
        if args is before:
            return False
        if args.get("start_over"):
            self.start_over()
            return True
        step = args.get("step")
        if not isinstance(step, str) or step not in NAMES:
            return False
        self.open_at(step)
        return True

    def _on_hide(self) -> None:
        self._shown = self._checking = False
        self.asking = ""
        self._leave_step()
        self.brain.leave()
        self.ctx.release(HOLD)
        self.changed()                          # a key or password box is emptied only by a redraw

    def _get_progress(self) -> None:
        def answer(status: int, data: Any) -> None:
            if not self._shown:
                return
            if 200 <= status < 300 and isinstance(data, dict):
                self._read_progress = True
                self._got_progress(data)
            else:
                self.ctx.after(RETRY, self._get_progress)
            if not self.known:
                self.known = True
                self._load_step()
            self.changed()
        self.ctx.api.get("/setup/progress", None, answer)

    def _got_progress(self, data: dict) -> None:
        self.done |= {step for step in data.get("done") or [] if step in NAMES}
        self.finished = data.get("finished") is True
        if self.finished:
            self._tell_shell()
        saved = data.get("step")
        # Opened again after it was finished, setup starts from the top.
        if not self._moved and not self.finished and saved in NAMES and saved != self.step:
            self._turn_to(saved)

    def _tell_shell(self) -> None:
        """Until this is set, starting Harbor opens setup (card/shell.py first_run)."""
        self.ctx.save_setting(FINISHED_KEY, True)

    # --- the steps ----------------------------------------------------------------------------

    def open_at(self, step: str) -> None:
        """Show one step. A name setup doesn't have changes nothing."""
        if step in NAMES:
            self._move(step)

    def start_over(self) -> None:
        self._move("model")

    def _move(self, step: str, done: str = "") -> None:
        """Go to a step and save it, with the one just done."""
        self._moved = self.known = True
        if done:
            self.done.add(done)
        self._turn_to(step)
        self._save(step=step, **({"done": done} if done else {}))
        self.changed()

    def _turn_to(self, step: str) -> None:
        self._leave_step()
        self.asking = ""
        self.step = step
        if self._shown:
            self._load_step()

    def _save(self, **progress: Any) -> None:
        # Only the newest place matters, but each finished step does.
        self.outbox.add("put", "/setup/progress", progress, key=progress.get("done") or "place")

    def _make(self, name: str) -> spec.Model:
        if name not in self._made:
            part = self._made[name] = self.adopt(self._makers[name](self.ctx))
            if name == "local":
                part.on_change(self._models_changed)
            if name == "cloud":
                part.saved = self.brain.refresh
                if not self.brain.ready:        # with no model here, the provider answers everything
                    part.prefer("everything")
                part.alone = self.brain.phase() == "none"
        return self._made[name]

    def _load_step(self) -> None:
        own = {"computer": self.computer, "about": self.about, "tabs": self.tabs, "howto": self.question}
        if self.step in own:
            own[self.step].load()
        elif self.step in self._makers:
            self._load_part(self.step)
        if self.step == "howto":
            self.brain.refresh()                # a provider connected a moment ago counts
        self._load_choice()

    def _load_part(self, name: str) -> None:
        if name not in self._loaded:
            self._loaded.add(name)
            self._make(name).load()

    def _load_choice(self) -> None:
        """The model step's own parts load when they come on screen."""
        if not self._shown or self.step != "model":
            return
        if self.brain.phase() != "starting" and self.brain.choice() == "cloud":
            self._load_part("cloud")
        elif OTHER_MODELS in self.open:
            self._load_part("local")

    def _leave_step(self) -> None:
        for name in self._loaded:
            leave = getattr(self._made[name], "leave", None)
            if leave:
                leave()
        self._loaded.clear()

    def _brain_changed(self) -> None:
        self._load_choice()
        self.changed()

    def _models_changed(self) -> None:
        """Something changed in the list of models: ask once whether Harbor can answer now."""
        if self._shown and not self._checking:
            self._checking = True

            def check() -> None:
                self._checking = False
                self.brain.refresh()
            self.ctx.after(1, check)
        self.changed()

    # --- presses ------------------------------------------------------------------------------

    def do_step_go(self, index: int) -> None:
        self._move(NAMES[index])

    def do_step_open(self, step: str) -> None:
        self.open_at(step)

    def do_step_next(self) -> None:
        if self.step == "about" and self.about.go_on():
            self.changed()
            return
        if self.step == "tabs":
            self.tabs.keep()
        self._on(done=self.step)

    def do_step_skip(self) -> None:
        if self.step == "about" and self.about.skip():
            self.changed()
            return
        self._on()

    def _on(self, done: str = "") -> None:
        place = NAMES.index(self.step) + 1
        if place < len(NAMES):
            self._move(NAMES[place], done)

    def do_step_back(self) -> None:
        if self.step == "about" and self.about.back():
            self.changed()
            return
        self._move(NAMES[max(0, NAMES.index(self.step) - 1)])

    def do_setup_not_now(self) -> None:
        self.question.stop()
        self._save(step=self.step)
        self.ctx.open("ask")

    def do_setup_finish(self) -> None:
        self.question.stop()
        self.about.outbox.flush()
        self.finished = True
        self.done.add(self.step)
        self._save(finished=True, done=self.step)
        self._tell_shell()
        self.ctx.open("ask")

    def do_setup_choose(self, where: str) -> None:
        self.brain.choose(where)

    def do_more(self, name: str, is_open: bool) -> None:
        super().do_more(name, is_open)
        self._load_choice()

    # --- what it shows ------------------------------------------------------------------------

    def view(self) -> spec.View:
        if not self.known:
            return spec.View(body=(spec.Spinner("Starting Harbor…"),), bottom=(self._buttons(),))
        title, says = self.about.heading() if self.step == "about" else HEADINGS[self.step]
        done = tuple(i for i, name in enumerate(NAMES) if name in self.done)
        top = spec.Steps(tuple(title for _, title in STEPS), NAMES.index(self.step), done, ("step_go",))
        body = (spec.Text(title, "title"), spec.Text(says, tone="muted"), *self._blocks())
        # The model step and the first question say how the model is doing in their own place.
        line = () if self.step in ("model", "howto") else (self.brain.line(),)
        return spec.View(top=(top,), body=body, bottom=(*line, self._buttons()),
                         follow=self.step == "howto" and bool(self.question.asked))

    def _buttons(self) -> spec.Controls:
        items: list[spec.Button] = [spec.Button("Not now", ("setup_not_now",), "link")]
        if self.step != "model":
            items.append(spec.Button("Back", ("step_back",)))
        asks = self.step == "about" and self.about.asking_one
        if self.step == "accounts" or asks:
            items.append(spec.Button("Skip", ("step_skip",)))
        if self.step == "extras":
            items.append(spec.Button("Finish", ("setup_finish",), "primary"))
        else:
            # One main button a page: the model step's own comes first while it waits on a press.
            style = "pill" if self.step == "model" and self._waits() else "primary"
            items.append(spec.Button("Continue", ("step_next",), style))
        return spec.Controls(tuple(items), "spread")

    def _waits(self) -> bool:
        return self.brain.choice() == "local" and self.brain.phase() in ("get", "stopped", "failed")

    def _blocks(self) -> tuple:
        if self.step == "model":
            return self._model_blocks()
        own = {"computer": self.computer, "about": self.about, "tabs": self.tabs, "howto": self.question}
        return tuple((own[self.step] if self.step in own else self._make(self.step)).blocks())

    def _model_blocks(self) -> tuple:
        brain = self.brain
        device, phase, choice = brain.device_row(), brain.phase(), brain.choice()
        blocks: list[Any] = []
        if phase == "starting":
            return (spec.Card(brain.local_rows(), key="model"), self._small_print())
        if choice == "cloud":
            first = brain.local_rows() if phase in ("ready", "none") else ()
            blocks += [spec.Card((*device, *first), key="model")] if device or first else []
            blocks.append(spec.Text("Your questions, and what Harbor reads to answer them, go to the provider "
                                    "you connect.", tone="muted"))
            blocks += self._make("cloud").blocks()
            if phase not in ("ready", "none"):
                blocks.append(self._other("local", "Use a model on this computer instead"))
        else:
            blocks += [spec.Card((*device, *brain.local_rows()), key="model"),
                       self._other("cloud", "Use a cloud provider instead"), self._other_models()]
        return (*blocks, self._small_print())

    @staticmethod
    def _other(where: str, label: str) -> spec.Controls:
        return spec.Controls((spec.Button(label, ("setup_choose", where), "link"),))

    def _other_models(self) -> spec.More:
        is_open = OTHER_MODELS in self.open
        return spec.More("Choose a different model", is_open, ("more", OTHER_MODELS),
                         tuple(self._make("local").blocks()) if is_open else ())

    @staticmethod
    def _small_print() -> spec.Controls:
        return spec.Controls((spec.Text("Harbor is for people 18 and over.", "footnote", "muted"),
                              spec.Button("Privacy policy", ("open_link", PRIVACY), "link")))
