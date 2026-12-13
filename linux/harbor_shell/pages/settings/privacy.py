"""Settings › Privacy: accounts, what Harbor may do without asking, what it reads and learns,
the addresses each mail account sends as, the passphrase of
Harbor's own password file, and deleting what it keeps.

IMPORTANT rules:
- A setting that couldn't be read is never shown as off. It says so, and where the setting lets
  Harbor do or read something, it still offers to turn it off.
- Full access is offered only when the service says it can be: its `full_access_unavailable` is
  "". Missing means no. It is never drawn as on from a guess, and one that is on can always be
  turned off.
- Nothing is deleted without a question that names what goes and what stays.
"""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

from . import spec
from .accounts import AccountsPart, Nest, button, confirm
from .aliases import AliasesPart
from .model import CHECKING, Part
from .passphrase import PassphrasePart
from .vault import VaultPart

FULL_ACCESS = ("Harbor will run commands on this computer, change and move files, write drafts and tidy your mailbox "
               "without asking. It still asks before it sends anything as you, changes your calendar or contacts, "
               "deletes a folder or many files at once, or touches saved passwords. You can turn it off here at "
               "any time.")
FORGET_LEARNED = ("This deletes your learned routines and patterns, and the reminders and holds Harbor added on its "
                  "own. Anything you edited or finished stays. If Harbor may still learn, it starts again from "
                  "nothing.")
FORGET_LOG = "This deletes the private log of your requests on this computer. It can't be undone."
FORGET_FACTS = ("This deletes what Harbor learned from your mail and the text it kept from attachments. Your mail "
                "isn't changed.")
RESET = ("This signs Harbor out of your accounts. It deletes its copies of your mail, messages, notes, calendar and "
         "reminders, your chats, what it learned, its saved keys and its settings. The downloaded model stays, and so "
         "does everything outside Harbor. It can't be undone.")
RESET_ENCRYPTED = " Harbor's encrypted folder stays, empty, and so does its key."
RESET_UNANSWERED = ("No answer came back, so Harbor can't say whether it was reset. It starts again now, and finishes "
                    "the reset if it had begun.")
RESET_UNSURE = "Harbor started again, but it couldn't confirm that everything was deleted. Reset it again."
MAIL_LINES = {"live": "Finds dates and deadlines in older mail and shows the important ones on the Brief.",
              "shadow": "Finds them but shows nothing, so you can check them first.",
              "off": "Harbor doesn't read older mail for suggestions."}
READS = {                                   # key: (path, title, what it does)
    "attachments": ("/assistant/attachments/background", "Read new attachments",
                    "Lets Harbor find a file by what's inside it. The text is kept for 30 days."),
    "history": ("/browser-history", "Browser history",
                "Lets Harbor answer questions about sites you visited. It keeps the site, the page and the title."),
}
ROUTES = {"mode": "/mode", "rules": "/permissions", "learning": "/behavior/settings", "log": "/use_log",
          "mail": "/assistant/mail_memory", **{key: row[0] for key, row in READS.items()}}
POLICY = "https://github.com/adjad/Harbor/blob/main/PRIVACY.md"


LOOKS, LOOK_EVERY = 10, 3.0                  # the service checks Full access for a moment after it starts


def _sentences(lines: Any) -> list[str]:
    return [line.strip() for line in lines if isinstance(line, str) and line.strip()]


class PrivacyPart(Nest, Part):
    def __init__(self, ctx: Any):
        super().__init__(ctx)
        self.accounts = self.adopt(AccountsPart(ctx))
        self.aliases = self.adopt(AliasesPart(ctx))
        self.accounts.listed = self.aliases.look
        self.secrets = self.adopt(PassphrasePart(ctx))
        self.vault = self.adopt(VaultPart(ctx))
        self._looks = 0
        self._stop_look: Any = None
        self.got: dict[str, dict] = {}              # the last answer of each route
        self.unread: dict[str, tuple[int, str]] = {}
        self._epoch = 0                             # raised with each press of the learning switch
        self.working = ""                           # the deletion being done
        self.said: dict[str, tuple[str, str]] = {}  # deletion -> (what happened, tone)
        self._left: list[str] = []                  # what the service said it couldn't delete in a reset
        self._reset_over = False                    # the start after it said how the reset ended

    def load(self) -> None:
        for part in self.parts:
            part.load()
        self._looks = LOOKS
        for key in ROUTES:
            self._look(key)

    def leave(self) -> None:
        self._looks = 0
        if self._stop_look:
            self._stop_look()
            self._stop_look = None
        for part in self.parts:
            if hasattr(part, "leave"):
                part.leave()
        # How a reset ended stays: the card opens setup by itself then, and this is where it can be read.
        self.said = {key: said for key, said in self.said.items() if key == "reset"}

    def _look(self, key: str) -> None:
        def done(data: dict) -> None:
            self.got[key] = data
            self.unread.pop(key, None)
            if key == "mode" and data.get("full_access_unavailable"):
                self._look_later()

        def failed(status: int, why: str) -> None:
            self.unread[key] = (status, why)
            self.got.pop(key, None)
        self.read(key, ROUTES[key], done, failed)

    def _look_later(self) -> None:
        if self._looks and not self._stop_look:
            self._looks -= 1
            self._stop_look = self.ctx.after(LOOK_EVERY, self._look_again)

    def _look_again(self) -> None:
        self._stop_look = None
        self._look("mode")

    def do_privacy_check(self, key: str) -> None:
        self._look(key)
        self.changed()

    def _keep(self, key: str) -> Any:
        return lambda data: self.got.update({key: {**self.got.get(key, {}), **data}})

    # --- what Harbor may do

    def do_privacy_full(self, on: bool) -> None:
        if on:
            self.asking = "privacy_full"
            self.changed()
        else:
            self._set_mode({"full_access": False})

    def do_privacy_full_yes(self) -> None:
        self.asking = ""
        self._set_mode({"full_access": True})

    def do_privacy_read_only(self, on: bool) -> None:
        self._set_mode({"read_only": on})

    def _set_mode(self, body: dict) -> None:
        shown = {**self.got.get("mode", {}), **body}
        self.change("mode", shown, "post", "/mode", body, self._keep("mode"), lambda _why: self._look("mode"))

    def do_privacy_rule(self, tool: str, scope: str) -> None:
        def done(_data: dict) -> None:
            self._look("rules")
        self.change("rules", self.got.get("rules"), "delete", f"/permissions/{quote(tool, safe='')}"
                    f"?scope={quote(scope, safe='')}", {}, done, lambda _why: self._look("rules"))

    # --- what it reads and learns

    def do_privacy_read(self, key: str, on: bool) -> None:
        self.change(key, on, "put", READS[key][0], {"enabled": on}, self._keep(key), lambda _why: self._look(key))

    def do_privacy_mail(self, mode: str) -> None:
        self.change("mail", mode, "put", "/assistant/mail_memory/settings", {"mode": mode}, self._keep("mail"),
                    lambda _why: self._look("mail"))

    def do_privacy_facts(self, on: bool) -> None:
        def done(_data: dict) -> None:
            self.got["mail"] = {**self.got.get("mail", {}), "facts": {"enabled": on}}
        self.change("facts", on, "put", "/assistant/mail_memory/facts", {"enabled": on}, done,
                    lambda _why: self._look("mail"))

    def do_privacy_log(self, on: bool) -> None:
        self.change("log", on, "post", "/use_log", {"enabled": on}, self._keep("log"), lambda _why: self._look("log"))

    def do_privacy_learning(self, on: bool) -> None:
        if not on:
            return self._set_learning({"enabled": False})
        # Turning it on takes a check first; its number proves nothing changed in between.
        self._epoch += 1
        epoch, self._wanted["learning"] = self._epoch, True
        self.problems.pop("learning", None)

        def answer(status: int, data: Any) -> None:
            if epoch != self._epoch:
                return                              # turned off again meanwhile
            if 200 <= status < 300 and isinstance(data, dict):
                return self._set_learning({"enabled": True, "control_epoch": data.get("control_epoch")})
            self._wanted.pop("learning", None)
            self.problems["learning"] = spec.problem(status, data)
            self.changed()
        self.ctx.api.post("/behavior/settings/check", {}, answer)
        self.changed()

    def _set_learning(self, body: dict) -> None:
        self._epoch += 1
        self.change("learning", body["enabled"], "put", "/behavior/settings", body, self._keep("learning"),
                    lambda _why: self._look("learning"))

    # --- deleting

    def _delete(self, key: str, method: str, path: str, body: dict, done: Any, failed: Any = None) -> None:
        if self.working:
            return
        self.asking, self.working = "", key
        self.said.pop(key, None)

        def answer(status: int, data: Any) -> None:
            self.working = ""
            if 200 <= status < 300:
                self.said[key] = done(data if isinstance(data, dict) else {})
            else:
                self.said[key] = (failed(status) if failed else None) or (spec.problem(status, data), "bad")
            self.changed()
        getattr(self.ctx.api, method)(path, body, answer)
        self.changed()

    def do_privacy_forget(self) -> None:
        def done(data: dict) -> tuple[str, str]:
            if data.get("files_failed"):
                return "Some files couldn't be deleted. Try again.", "warn"
            return "Harbor forgot what it learned.", "good"
        self._delete("learned", "delete", "/behavior/data", {"confirm": True}, done)

    def do_privacy_forget_log(self) -> None:
        def done(_data: dict) -> tuple[str, str]:
            self._look("log")
            return "The log is deleted.", "good"
        self._delete("log", "post", "/use_log/delete", {}, done)

    def do_privacy_forget_facts(self) -> None:
        def done(data: dict) -> tuple[str, str]:
            self._look("mail")
            if data.get("complete") is False or data.get("ok") is False:
                return "Some of it couldn't be deleted. Try again.", "warn"
            return "Harbor forgot what it learned from your mail.", "good"
        self._delete("facts", "post", "/assistant/mail_memory/forget_facts", {}, done)

    def do_privacy_reset(self) -> None:
        """The service deletes, and the start after it deletes once more and has the last word
        ("was_reset"). Only then is Harbor said to be reset, and never without what is left."""
        self._left, self._reset_over = [], False

        def done(data: dict) -> tuple[str, str]:
            problems = [p for p in data.get("problems") or () if isinstance(p, dict)]
            # Files are tried again by the next start, which names the ones that are still there.
            self._left = _sentences(p.get("detail") for p in problems if p.get("part") != "files")
            now = _sentences(p.get("detail") for p in problems)
            self.ctx.shell.restart_service(self._restarted)
            if self._reset_over:
                return self.said["reset"]
            if now or data.get("ok") is not True:
                return "\n".join(["Harbor couldn't delete everything. It starts again now and tries once more.",
                                  *now]), "warn"
            return "Harbor is being reset. It starts again now.", "plain"

        def failed(status: int) -> tuple[str, str] | None:
            if status not in (0, 503):              # 503: it was reset, and only a new start is missing
                return None
            self.ctx.shell.restart_service(self._restarted)
            return self.said["reset"] if self._reset_over else (RESET_UNANSWERED, "warn")
        self._delete("reset", "post", "/assistant/reset_harbor", {"confirm": "reset harbor"}, done, failed)

    def _restarted(self, problem: str) -> None:
        if self._reset_over:
            return
        self.said["reset"] = ("\n".join([
            f"Harbor didn't start again, so the reset may not be finished. {problem}" if problem else RESET_UNSURE,
            *self._left]), "warn")
        if not problem:
            self.load()
        self.changed()

    def was_reset(self, left: list[str]) -> None:
        """The start after a reset finished it. `left` is what is still there."""
        self._reset_over = True
        left = list(dict.fromkeys([*self._left, *_sentences(left)]))
        self.said["reset"] = ("\n".join(["Harbor was reset, but something is left:", *left]), "warn") if left \
            else ("Harbor was reset.", "good")

    # --- drawing

    def blocks(self) -> tuple:
        secrets, vault = self.secrets.blocks(), self.vault.blocks()
        return (spec.Group("Accounts", self.accounts.blocks() + self.aliases.blocks()),
                spec.Group("What Harbor may do", (spec.Card(self._may_rows(), key="may"), *self._rules())),
                spec.Group("What Harbor reads", (spec.Card(self._read_rows(), key="reads"),)),
                spec.Group("What Harbor learns", (spec.Card(self._learn_rows(), key="learns"),)),
                *((spec.Group("Saved passwords", secrets),) if secrets else ()),
                *((spec.Group("Encryption", vault),) if vault else ()),
                spec.Group("Delete what Harbor keeps", (spec.Card(self._delete_rows(), key="delete"),)),
                spec.Card((spec.Row("Privacy policy", "What Harbor keeps, and what can leave this computer.",
                                    controls=(button("Open", "open_link", POLICY),)),), key="policy"))

    def _unknown(self, key: str, title: str, *off: Any) -> tuple:
        """The row for a setting not read yet, or not readable. `off` turns it off all the same."""
        if key not in self.unread:
            return (spec.Row(title, CHECKING),)
        controls = [button("Check again", "privacy_check", key)]
        if off:
            controls.append(button("Turn off", *off))
        return (spec.Row(title, f"Harbor couldn't check this. {self.unread[key][1]}", "warn", tuple(controls)),
                *self.note(key))

    def _switch(self, key: str, title: str, detail: str, on: bool, *action: Any, amber: bool = False) -> tuple:
        return (spec.Row(title, detail, controls=(spec.Switch(title, on, action, amber=amber),)), *self.note(key))

    def _may_rows(self) -> tuple:
        mode = self.wanted("mode", self.got.get("mode"))
        if not mode or "full_access" not in mode:
            return self._unknown("mode", "What Harbor may do", "privacy_full", False)
        rows: list[Any] = []
        if self.asking == "privacy_full":
            rows.append(confirm("Turn on full access?", FULL_ACCESS, "Turn on", "privacy_full_yes", danger=False))
        elif mode["full_access"] or mode.get("full_access_unavailable") == "":
            detail = "Harbor works without asking first, except for the most serious things." if mode["full_access"] \
                else "Harbor asks before it changes anything."
            rows.append(spec.Row("Full access", detail, controls=(
                spec.Switch("Full access", mode["full_access"], ("privacy_full",), amber=True),)))
        elif why := mode.get("full_access_unavailable"):
            rows.append(spec.Row("Full access", str(why)))
        rows.append(spec.Row("Only look", "Harbor can read and answer, but changes nothing.", controls=(
            spec.Switch("Only look", mode["read_only"], ("privacy_read_only",)),)))
        return (*rows, *self.note("mode"))

    def _rules(self) -> tuple:
        """The "always allow" and "always block" answers given so far, each with a way back."""
        rules = self.got.get("rules")
        if rules is None:
            return (spec.Card(self._unknown("rules", "Your standing answers"), key="rules"),) \
                if "rules" in self.unread else ()
        rows = []
        for tool, answers in sorted((rules.get("grants") or {}).items()):
            for kind, words in (("allow", "Always allowed"), ("deny", "Always blocked")):
                for rule in answers.get(kind) or ():
                    scope = rule.get("scope") or "*"
                    what = rule.get("summary") or ("" if scope == "*" else f"Only {scope}")
                    rows.append(spec.Row(tool.replace("_", " ").capitalize(), f"{words}. {what}".rstrip(" ."),
                                         controls=(button("Remove", "privacy_rule", tool, scope),),
                                         key=f"rule:{tool}:{kind}:{scope}"))
        head = spec.Row("Your standing answers", "Harbor asks again after you remove one." if rows else
                        "None. When Harbor asks, you can tell it to always allow or always block something.")
        return (spec.Card((head, *rows, *self.note("rules")), key="rules"),)

    def _read_rows(self) -> tuple:
        rows = list(self._mail_rows())
        for key, (_, title, detail) in READS.items():
            if key in self.got:
                on = self.wanted(key, self.got[key].get("enabled") is True)
                rows += self._switch(key, title, detail, on, "privacy_read", key)
            elif self.unread.get(key, (0, ""))[0] != 404:       # 404: this computer's Harbor has no such thing
                rows += self._unknown(key, title, "privacy_read", key, False)
        return tuple(rows)

    def _mail_rows(self) -> tuple:
        mail = self.got.get("mail")
        if mail is None:
            return self._unknown("mail", "Suggestions from mail", "privacy_mail", "off")
        mode = self.wanted("mail", mail.get("mode"))
        facts = self.wanted("facts", (mail.get("facts") or {}).get("enabled") is True)
        return (spec.Row("Suggestions from mail", f"{MAIL_LINES.get(mode, '')} It reads your last 90 days of mail "
                         "while you're away from this computer. If a cloud model does everything, your mail goes to "
                         "it for this, up to 200 days back.".strip(), under=True, controls=(
                             spec.Chips("Suggestions from mail", (("live", "Show important"), ("shadow", "Only record"),
                                                                  ("off", "Off")), mode, ("privacy_mail",)),)),
                *self.note("mail"),
                *self._switch("facts", "Learn facts from mail", "Trips, bills, people and plans, so you can ask "
                              "about them later.", facts, "privacy_facts"))

    def _learn_rows(self) -> tuple:
        learning, log = self.got.get("learning"), self.got.get("log")
        rows: list[Any] = []
        if learning is None:
            rows += self._unknown("learning", "Learn my routines", "privacy_learning", False)
        else:
            rows += self._switch("learning", "Learn my routines", "Harbor notices what you do at the same time each "
                                 "week and helps with it. A short list can go with your question when a cloud model "
                                 "answers it.", self.wanted("learning", learning.get("enabled") is True),
                                 "privacy_learning")
        if log is None:
            rows += self._unknown("log", "Keep a log of my requests", "privacy_log", False)
        else:
            rows += self._switch("log", "Keep a log of my requests", "It stays on this computer, and each day's log "
                                 "is deleted after 90 days.", self.wanted("log", log.get("enabled") is True),
                                 "privacy_log")
        return (*rows, spec.Row("What Harbor learned", "See it, change it or remove it.", action=("go", "learned")))

    def _delete_rows(self) -> tuple:
        encrypted = (self.vault.state or {}).get("state", "off") != "off"
        return (*self._deletion("learned", "What Harbor learned", "Routines, patterns, and what it added on its own.",
                                "Forget", "Forget what Harbor learned?", FORGET_LEARNED, "privacy_forget"),
                *self._deletion("facts", "What it learned from mail", "Facts from mail and text from attachments.",
                                "Forget", "Forget what Harbor learned from mail?", FORGET_FACTS,
                                "privacy_forget_facts"),
                *self._deletion("log", "The log of your requests", "Kept on this computer for up to 90 days.",
                                "Delete", "Delete the log?", FORGET_LOG, "privacy_forget_log"),
                *self._deletion("reset", "Everything", "Start again as if Harbor was new.", "Reset Harbor",
                                "Reset Harbor?", RESET + (RESET_ENCRYPTED if encrypted else ""),
                                "privacy_reset"))

    def _deletion(self, key: str, title: str, detail: str, label: str, question: str, message: str,
                  verb: str) -> tuple:
        if self.asking == f"privacy_delete:{key}" and key == "reset":
            google = self.accounts.google
            google.check(self.asking)
            return (google.ask(question, message, label, verb, note=google.for_reset()),)
        if self.asking == f"privacy_delete:{key}":
            return (confirm(question, message, label, verb),)
        control: Any = spec.Spinner("Deleting…") if self.working == key else \
            button(label, "ask", f"privacy_delete:{key}", enabled=not self.working)
        note = (spec.Note(*self.said[key]),) if key in self.said else ()
        return (spec.Row(title, detail, controls=(control,), key=f"delete:{key}"), *note)
