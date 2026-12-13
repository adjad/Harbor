"""Ask with invented chats, for pictures."""
from __future__ import annotations

ANSWER = ("You have a quiet afternoon on **Thursday**. Here is what is coming up:\n\n"
          "- **2:00 PM:** Call the *library* about the late book\n"
          "- **3:30 PM:** Finish `draft-two.txt`, about 45 minutes\n\n"
          "Nothing clashes. Would you like a reminder for the call?")
ROUTED = {"type": "routed", "model": "harbor-local", "role": "agent", "route_source": "model", "needs_tools": True,
          "reason": "It asks about the calendar."}


def _ready(ctx) -> None:
    ctx.abilities |= {"look", "voice", "settings", "day", "ideate", "learned", "research", "setup"}
    ctx.settings["userName"] = "Sam"
    ctx.api.reply("GET", "/chats", {"chats": [{"id": "c1", "title": "Plan the garden"},
                                               {"id": "c2", "title": "Trip packing list"}]})
    ctx.api.reply("GET", "/assistant/ask/suggestions", {"prompts": [
        "What's due this week?", "What did Priya say about the boat?",
        "Anything in my email I still need to reply to?"], "nudged": []})


def _ask(view, question: str, *events: dict):
    view.model.box = question
    view.model.submit()
    stream = view.ctx.api.streams[-1]
    stream.send(*events)
    return stream


def home(ctx):
    _ready(ctx)


def commands(ctx):
    _ready(ctx)

    def typed(view):
        view.model.box = "/"
        view._draw()

    return typed


def answer(ctx):
    _ready(ctx)

    def asked(view):
        stream = _ask(view, "What's on for this afternoon?", ROUTED,
                      {"type": "tool_call", "name": "get_my_day_plan", "decision": "allow"},
                      {"type": "tool_result", "result": "Two items"}, {"type": "delta", "text": ANSWER}, {"type": "done"})
        stream.finish()
        view._open_details.add(id(view.model.turns[-1]))

    return asked


def writing(ctx):
    _ready(ctx)

    def asked(view):
        _ask(view, "What's on for this afternoon?", ROUTED, {"type": "reasoning", "text": "Look at the calendar first."},
             {"type": "delta", "text": ANSWER[:110]})
        view.model.box = "And tomorrow?"
        view._draw()

    return asked


def working(ctx):
    _ready(ctx)
    return lambda view: _ask(view, "Move my notes from last week into the Archive folder", ROUTED,
                             {"type": "status", "text": "Looking through your notes…"}) and None


def approval(ctx):
    _ready(ctx)

    def asked(view):
        _ask(view, "Move my notes from last week into the Archive folder", ROUTED,
             {"type": "confirm", "id": "a1", "request_id": "r1", "tool": "move_file", "grantable": True,
              "reason": "Harbor wants to move 3 files.", "scope_hint": "~/Notes",
              "preview": "~/Notes/monday.md\n~/Notes/tuesday.md\n~/Notes/friday.md\n  to ~/Notes/Archive/"})

    return asked


def draft(ctx):
    _ready(ctx)

    def asked(view):
        _ask(view, "Tell Priya I'm running ten minutes late", ROUTED,
             {"type": "message_draft", "to": "Priya", "text": "Hi Priya, I'm running about ten minutes late. See you soon!"},
             {"type": "done"}).finish()

    return asked


def attached(ctx):
    _ready(ctx)

    def add(view):
        from . import attachments

        view.model.attach(attachments.document("garden-plan.pdf", b"invented"))

    return add


def failed(ctx):
    _ready(ctx)

    def asked(view):
        _ask(view, "Summarize the news about tides", {"type": "error", "message": "The model stopped before it answered."})

    return asked


def report(ctx):
    _ready(ctx)

    def asked(view):
        _ask(view, "How tall is the lighthouse?", ROUTED, {"type": "delta", "text": "About forty metres."},
             {"type": "done"}).finish()
        view._set_report(view.model.turns[-1])

    return asked


def down(ctx):
    _ready(ctx)
    ctx.shell.state = {"state": "down", "detail": ""}


def no_model(ctx):
    _ready(ctx)
    ctx.shell.state = {"state": "down", "download_gb": 3.3,
                       "detail": "Harbor has no model yet, so it can't answer. The download is 3.3 GB."}


def vault_question(ctx):
    _ready(ctx)
    ctx.shell.state = {"state": "down", "detail": "Turn on the vault?", "vault_question": {
        "pending": "on", "title": "Turn on the vault?", "yes": "Turn on", "no": "Not now",
        "text": "This moves your data into an encrypted vault and can take minutes. Harbor starts when it's done."}}


def vault_locked(ctx):
    _ready(ctx)
    ctx.shell.state = {"state": "down", "detail": "Enter your password file's passphrase to open Harbor's vault.",
                       "vault_locked": {"needs": "passphrase", "recovery": True,
                                                                         "passphrase_too": False}}



SCENES = {"home": home, "commands": commands, "answer": answer, "writing": writing, "working": working,
          "approval": approval, "draft": draft, "attached": attached, "failed": failed, "report": report, "down": down, "no_model": no_model,
          "vault_question": vault_question, "vault_locked": vault_locked}
