"""Texts through a paired Android phone and KDE Connect (service/providers/messages)."""
from __future__ import annotations

import importlib.util

AREA = "messages"

# The three tools for scheduled sends serve mail and texts alike, so either is enough.
TOOLS = {
    "send_message": ("send_message",), "draft_message": (), "view_messages": (), "summarize_messages": (),
    "read_message_attachments": (), "schedule_send": (), "cancel_scheduled_send": (), "list_scheduled_sends": (),
}
SCHEDULE = ("schedule_send", "cancel_scheduled_send", "list_scheduled_sends")


def tools() -> dict[str, str]:
    from service.providers.messages import source
    from service.linux import executors
    why = source.why_not()
    can_mail = executors.available("send_email")
    return {name: "" if can_mail and name in SCHEDULE else why for name in TOOLS}


def doctor() -> list[tuple[str, str, str]]:
    from service.providers.messages import source
    if source.chosen() is None:
        return [("texts", "missing", source.OFF)]
    _kind, detail = source.SOURCE.state
    return [("texts", "limited", detail or
             "Reads and sends texts through your phone. It can't tell whether a text was delivered.")]


def start(app) -> None:
    from service.linux import executors
    from service.providers.messages import send, setup, source
    # can_run answers from what Harbor already knows, and never asks the phone.
    executors.register("send_message", send.send_message, calls_begin=True, can_run=source.could_send)
    source.SOURCE.start()
    if importlib.util.find_spec("service.setup.connections") is not None:     # the Settings screens' part
        setup.register()
