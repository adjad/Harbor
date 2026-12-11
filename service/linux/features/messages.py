"""Texts through a paired Android phone (service/providers/messages), and the phone app's
link to this computer (service/phone_gateway)."""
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
    from service.platforms.base import NO_WHATSAPP
    from service.providers.messages import source
    rows = []
    phone = source.chosen()
    if phone is None:
        rows.append(("texts", "missing", source.OFF))
    else:
        kind, detail = source.SOURCE.state
        rows.append(("texts", "limited", detail or
                     "Reads and sends texts through your phone. It can't tell whether a text was delivered."))
    rows.append(("whatsapp", "missing", NO_WHATSAPP + "."))
    from service.phone_gateway.backend import linux_problem
    if problem := linux_problem():
        rows.append(("phone app", "missing", problem))
    return rows


def start(app) -> None:
    from service.linux import executors
    from service.providers.messages import send, setup, source
    executors.register("send_message", send.send_message, calls_begin=True)
    source.SOURCE.start()
    if importlib.util.find_spec("service.setup.connections") is not None:     # the Settings screens' part
        from service.phone_gateway import connection
        setup.register()
        connection.register()
    from service.linux import capabilities
    from service.phone_gateway.connection import watch_port
    capabilities.background(watch_port(), "phone-port")
