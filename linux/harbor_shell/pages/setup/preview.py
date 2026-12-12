"""Invented scenes for first-run setup (kit/preview.py)."""
from __future__ import annotations

from ..settings.preview import CPU, GPU, HOURS, KEYRING, NO_CLOUD, _account, _field, _kind, _model
from ..settings.fixtures.scenes import short, whole
from .about_you import NAME
from .model import NAMES

NEW = {"state": "untested", "name": "Example GPU", "kind": "gpu", "tokens_per_second": None, "detail": "",
       "recommend": "local", "why": ""}
TESTED = {**NEW, "state": "ok", "tokens_per_second": 24.1}
OFFLINE = ("The download didn't finish. Check your connection, then try again; it carries on from where it "
           "stopped. (example: timed out)")
CHECKS = [{"name": "Passwords", "state": "ok", "text": "Kept in your keyring."},
          {"name": "Notifications", "state": "ok", "text": "Your desktop shows them."},
          {"name": "Screen", "state": "ok", "text": "Harbor asks before it looks."}]
MISSING = [{"name": "Voice typing", "state": "missing",
            "text": "Install it with `sudo apt install example-voice`."},
           {"name": "Microphone", "state": "limited", "text": "No microphone was found."}]
KINDS = [
    _kind("google", "Google", "Mail and calendar.", connect="browser"),
    _kind("imap", "Email", "Any address with an app password.", [_account("sam@example.test")], fields=[
        _field("address", "Email", "email"), _field("password", "App password", "password")]),
    _kind("caldav", "Calendar", "Any calendar that shares over the web.", fields=[
        _field("address", "Address", "host")]),
    _kind("harbor_phone", "Harbor on your phone", "Ask from your phone.", connect="pair")]


def _extra(name, title, detail, size, state="absent", **more):
    return {"id": name, "title": title, "detail": detail, "size_mb": size, "state": state, "progress": None,
            "note": "", **more}


EXTRAS = [_extra("speech", "Voice typing", "Talk to Harbor instead of typing.", 480, "getting", progress=0.4),
          _extra("voice", "Spoken answers", "Harbor reads answers aloud.", 90, "ready"),
          _extra("ocr", "Text in pictures", "Harbor reads words in a screenshot.", 35)]


def _job(state, gigabytes, error="", reason=""):
    return {"id": "m1", "label": "Example model", "state": state, "done_bytes": int(gigabytes * 1e9),
            "total_bytes": int(6.1e9), "error": error, "reason": reason, "retrying": False}


def _setup(ctx, step, *jobs, ready=False, checks=CHECKS, **engine):
    """Setup open at `step`, with every answer its steps ask for."""
    ctx.api.reply("GET", "/setup/progress", {"finished": False, "step": step,
                                             "done": list(NAMES[:NAMES.index(step)])})
    ctx.api.reply("GET", "/setup/status", {"remote_only": False, "remote_model": None})
    ctx.api.reply("GET", "/engine/linux", {
        "local": True, "no_local_reason": "", "recommended": {"model": "m1", "why": ""},
        "choice": {"model": "auto", "device": "auto"}, "devices": [GPU, CPU], "no_device_reason": "",
        "device": TESTED if ready else NEW, "downloads": list(jobs), "loaded": ready, "memory_gb": 16.0,
        "search_model": {"installed": ready, "size_gb": 0.6},
        "models": [_model("m1", "Example model", 5.5, installed=ready, in_use=ready, recommended=True),
                   _model("m2", "Small example model", 2.5)], **engine})
    ctx.api.reply("GET", "/setup/computer", {"hardware": {}, "checks": checks})
    ctx.api.reply("GET", "/setup/accounts", {"kinds": KINDS})
    ctx.api.reply("GET", "/setup/extras", {"extras": EXTRAS})
    ctx.api.reply("GET", "/inference/cloud", NO_CLOUD)
    ctx.api.reply("GET", "/linux/secrets", KEYRING)
    ctx.api.reply("GET", "/linux/calendar/target", {"value": "", "choices": []})
    ctx.api.reply("GET", "/linux/calendar/day", {"value": "", "choices": []})
    ctx.api.reply("GET", "/platforms", {"platforms": []})
    ctx.api.reply("GET", "/profile", {
        "profile": {"name": "", "goals": [], "tone": "gentle", "detail": "thorough"}, "preview": [],
        "status": {"has_content": False, "local_only": True, "sent_to": ""}})
    ctx.api.reply("GET", "/assistant/hours", {**HOURS, "is_set": False})


def model(ctx):
    _setup(ctx, "model")


def downloading(ctx):
    _setup(ctx, "model", _job("downloading", 2.1))


def offline(ctx):
    _setup(ctx, "model", _job("failed", 2.1, OFFLINE, "offline"))


def no_model(ctx):
    _setup(ctx, "model", local=False, recommended=None, models=[], device={**NEW, "recommend": "cloud"},
           no_local_reason=("This computer doesn't have enough memory to run a model well. "
                            "Connect a cloud provider and Harbor will use that instead."))


def computer(ctx):
    """Two things missing, and the download going on below."""
    _setup(ctx, "computer", _job("downloading", 2.1), checks=[*CHECKS, *MISSING])


def accounts(ctx):
    _setup(ctx, "accounts", _job("downloading", 3.4))


def about_name(ctx):
    _setup(ctx, "about", _job("checking", 5.5))

    def invented_name(page):
        """The field suggests the name this account has, which doesn't belong in a picture."""
        about = page.model.about
        about.drafts[NAME] = "Sam"
        about.resets += 1
        about.changed()
    return invented_name


def about_hours(ctx):
    _setup(ctx, "about", ready=True)

    def skip_to_hours(page):
        for _ in range(3):
            page.model.act(("step_skip",))
    return skip_to_hours


def tabs(ctx):
    _setup(ctx, "tabs", ready=True)


def howto(ctx):
    _setup(ctx, "howto", ready=True)


def answered(ctx):
    _setup(ctx, "howto", ready=True)

    def ask(page):
        page.model.act(("try_ask", 0))
        ctx.api.streams[-1].send(
            {"type": "session", "id": "s1"},
            {"type": "delta", "text": "Yes, one. Robin asked whether Friday at ten still works for you."},
            {"type": "done"})
    return ask


def extras(ctx):
    _setup(ctx, "extras", ready=True)


SCENES = {**whole({"model": model, "downloading": downloading, "offline": offline, "no-model": no_model,
                   "computer": computer, "accounts": accounts, "about-name": about_name,
                   "about-hours": about_hours, "tabs": tabs, "howto": howto, "answered": answered, "extras": extras}),
          "computer-short": short(computer), "accounts-short": short(accounts)}
