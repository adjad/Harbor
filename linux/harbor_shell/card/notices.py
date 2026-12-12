"""What each hub event says on the desktop, and what its buttons do. No display or bus here.

The words and the rules are the Mac app's (OverlayModel.handleAssistantEvent and NudgeViews),
without its emoji and without naming a Mac."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

HANDLED = "handled"


@dataclass(frozen=True)
class Notice:
    key: str
    """The same key replaces the notification, and is shown once across restarts when it is durable."""
    title: str
    body: str = ""
    actions: list[tuple[str, str]] = field(default_factory=list)
    info: dict = field(default_factory=dict)
    page: str = "day"
    """Where pressing the notification itself leads, with `args` for that page."""
    args: dict = field(default_factory=dict)
    urgent: bool = False
    sound: str = ""
    """A name from the desktop's sound theme."""


@dataclass(frozen=True)
class Request:
    """What pressing a button does: a call to the service, and or a page."""

    path: str = ""
    body: Any = None
    page: str = ""
    args: dict = field(default_factory=dict)


class Malformed(ValueError):
    """Left unacknowledged, so the service offers it again after a repair."""


def _text(event: dict, key: str) -> str:
    value = event.get(key)
    return value if isinstance(value, str) else ""


def _need(event: dict, *keys: str) -> None:
    if not all(_text(event, key).strip() for key in keys):
        raise Malformed(event.get("type"))


def _joined(*parts: str, by: str = "\n") -> str:
    return by.join(p for p in parts if p)


def opening_lines(text: str, most: int = 4) -> str:
    """A brief's own first lines, without its list marks and bold."""
    lines = []
    for raw in text.splitlines():
        line = raw.strip()
        line = (line[2:] if line.startswith("- ") else line).replace("**", "").replace("•", "").strip()
        if line and not line.startswith("Let me know"):
            lines.append(line)
        if len(lines) == most:
            break
    return "\n".join(lines)


def for_event(event: dict, now: float | None = None) -> list[Notice] | None:
    """The notifications for an event: [] when there is nothing to say, None when the event is not
    one that is said at all. Raises Malformed."""
    maker = _MAKERS.get(event.get("type", ""))
    return None if maker is None else maker(event, time.time() if now is None else now)


def _id(event: dict, title: str) -> str:
    return f"{_text(event, 'event_id') or event.get('type')}:{title}"


def _said(title: str, body: str, event: dict, page: str = "day", **more: Any) -> list[Notice]:
    return [Notice(_id(event, title), title, body, page=page, **more)]


def _reminder(event, _now):
    _need(event, "title", "commitment_id", "stage")
    body = _joined(_text(event, "context"), _text(event, "when_label"), by=" · ")
    return [Notice(_text(event, "event_id") or f"reminder:{event['commitment_id']}:{event['stage']}",
                   event["title"], body)]


_OLD_KINDS = {"habit_missed", "habit_conflict", "cancel_likely", "day_preview", "contact_window"}


def _nudge(event, now):
    _need(event, "nudge_id", "title")
    nudge = event["nudge_id"]
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,200}", nudge) or not isinstance(event.get("body"), str):
        raise Malformed("nudge")
    expires = event.get("expires_at")
    if isinstance(expires, (int, float)) and not isinstance(expires, bool) and expires < now:
        return []
    title, body, because = event["title"], event["body"], _text(event, "because")
    rows = event.get("actions")
    rows = rows if isinstance(rows, list) else []
    if event.get("evidence_version") != 2 and event.get("kind") in _OLD_KINDS:
        contact = event["kind"] == "contact_window"
        title = "Review an older routine suggestion" if contact else "Review an older calendar suggestion"
        body = ("Source details for this older contact suggestion are unavailable; actual communication is unknown."
                if contact else "This suggestion used calendar plans. Whether the activity happened is unknown.")
        because = "Source details unavailable" if contact else "Calendar evidence; completion unknown"
        rows = []
    performed = event.get("auto_performed")
    done = {r["action_index"] for r in performed if isinstance(r, dict) and type(r.get("action_index")) is int} \
        if isinstance(performed, list) else None
    info: dict = {"nudge_id": nudge}
    summary, offered = [], False
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or not isinstance(row.get("type"), str):
            continue
        if (index in done) if done is not None else row.get("auto") is True:
            params = row.get("params") if isinstance(row.get("params"), dict) else {}
            what = {"add_reminder": "Added a reminder", "add_hold": "Placed a tentative hold"}.get(row["type"], "Done")
            name = params.get("title")
            summary.append(row.get("label") or (f"{what}: {name}" if name else what))
        elif row["type"] == "open_prompt" and not offered:
            offered = True
            params = row.get("params") if isinstance(row.get("params"), dict) else {}
            info.update(act_index=index, prompt=str(params.get("prompt") or ""))
    actions = []
    if summary:
        actions.append(("undo", "Undo"))
    if offered:
        actions.append(("do", "Do it"))
    actions += [("useful", "Useful"), ("not_now", "Not now"), ("wrong", "Wrong")]
    already = f"Already done: {'; '.join(summary)}" if summary else ""
    return [Notice(f"nudge:{nudge}:{_text(event, 'event_id')}", title, _joined(already, body, because), actions, info)]


def _attention(event, _now):
    _need(event, "title", "source_id")
    quoted = _text(event, "quote")
    return [Notice(f"attention:{event['source_id']}", f"Added a reminder: {event['title']}",
                   _joined(_text(event, "when_label"), f"“{quoted}”" if quoted else ""))]


def _harbor_did(event, _now):
    _need(event, "title", "record")
    return [Notice(f"did:{event['record']}", "Harbor did this", _joined(event["title"], _text(event, "detail")),
                   page="brief")]


def _urgent(event, _now):
    _need(event, "body", "notice")
    return _said("Needs your attention", event["body"], event, "brief", urgent=True)


def _kind(event) -> str:
    return "email" if event.get("channel") == "email" else "text"


def _sent(event, _now):
    kind, who = _kind(event), _text(event, "display") or "the person"
    if event.get("ok") is not True:
        return _said(f"Scheduled {kind} failed", f"Couldn't send to {who}: {_text(event, 'error') or 'no reason given'}",
                     event)
    if kind == "email" or event.get("delivery") in ("delivered", "sent"):
        return _said(f"{kind.capitalize()} sent", f"Your scheduled {kind} to {who} went out.", event)
    return _said("Scheduled text not confirmed",
                 f"Your scheduled text to {who} was handed over, but delivery isn't confirmed yet. "
                 "Check before sending it again.", event)


def _missed(event, _now):
    kind = _kind(event)
    return _said(f"Scheduled {kind} missed", f"Harbor wasn't running when your {kind} to "
                 f"{_text(event, 'display') or 'the person'} was due, so it wasn't sent.", event)


def _unknown(event, _now):
    _need(event, "notice_id", "display")
    kind = _kind(event)
    return _said(f"Not known whether your {kind} was sent", f"Harbor was interrupted while sending your {kind} to "
                 f"{event['display']}. It wasn't sent again. Check whether it arrived.", event)


def _brief(event, _now):
    _need(event, "text")
    if event.get("recomposed") is True:
        return []
    found = []
    for title, key in (("Today", "today_summary"), ("Messages", "messages_summary")):
        if _text(event, key).strip():
            found += _said(title, event[key], event, "brief")
    if found:
        return found
    part = "Evening" if event.get("part_of_day") == "evening" else "Morning"
    return _said(f"{part} brief", opening_lines(event["text"]), event, "brief")


def _plain(title: str, key: str, page: str = "day"):
    def make(event, _now):
        _need(event, key)
        return _said(title, event[key], event, page)
    return make


def _node(event, _now):
    _need(event, "title", "text")
    return _said(event["title"], opening_lines(event["text"]), event, "ask")


def _google(event, _now):
    _need(event, "account")
    when = event.get("expired_at")
    return [Notice(f"google-signin-expired:{event['account']}:{when if type(when) is int else 0}",
                   "Google sign-in expired", f"{event['account']}\nSign in again in Settings.",
                   page="settings", args={"section": "accounts"})]


def _codex(event, _now):
    _need(event, "title")
    title = {"completed": "Codex task finished", "failed": "Codex task needs attention"}.get(
        _text(event, "kind"), "Codex task may be stalled")
    return _said(title, _joined(event["title"], _text(event, "latest_update")), event)


_MAKERS = {
    "reminder": _reminder, "nudge": _nudge, "attention_added": _attention, "harbor_did": _harbor_did,
    "urgent_notice": _urgent, "scheduled_send_result": _sent, "scheduled_send_missed": _missed,
    "scheduled_send_unknown": _unknown, "daily_brief": _brief, "node_result": _node,
    "checkin": _plain("Evening check-in", "text"),
    "email_summary": _plain("Morning email summary", "summary", "brief"),
    "calendar_action_unknown": _plain("Not known whether your calendar changed", "error"),
    "reminder_action_unknown": _plain("Not known whether your reminder changed", "error"),
    "google_signin_expired": _google, "codex_task_update": _codex,
}


SOUNDS = {"alarm": "alarm-clock-elapsed", "reminder": "message-new-instant"}


def asked(event: dict, now: float | None = None) -> Notice | None:
    """One the service worded itself ("ui_notify"). None when its time has passed. Raises Malformed."""
    _need(event, "notice", "key", "title")
    expires = event.get("expires")
    if isinstance(expires, (int, float)) and not isinstance(expires, bool) \
            and expires < (time.time() if now is None else now):
        return None
    rows = event.get("actions")
    actions = [(row[0], row[1]) for row in (rows if isinstance(rows, list) else [])
               if isinstance(row, list) and len(row) == 2 and all(isinstance(x, str) and x for x in row)
               and row[0] != "default"]
    return Notice(f"asked:{event['key']}", event["title"], _text(event, "body"), actions, {"notice": event["notice"]},
                  urgent=event.get("urgency") == "critical", sound=SOUNDS.get(_text(event, "sound"), ""))


def pressed(action: str, info: dict) -> Request:
    """What to do for a button, or for the notification itself ("default")."""
    nudge = info.get("nudge_id")
    if nudge:
        base = f"/behavior/nudges/{quote(str(nudge), safe='')}"
        if action in ("useful", "not_now", "wrong"):
            return Request(f"{base}/feedback", {"verdict": action})
        if action == "undo":
            return Request(f"{base}/undo", {})
        if action == "do" and isinstance(info.get("act_index"), int):
            # The words go into Ask's box. The person reads and sends them.
            return Request(f"{base}/act", {"action_index": info["act_index"]}, "ask", {"prompt": info.get("prompt", "")})
    if info.get("notice") and action != "default":
        return Request("/linux/notify", {"notice": info["notice"], "action": action})
    return Request(page=info.get("page") or "day", args=info.get("args") or {}) if action == "default" else Request()


def refusal(answer: Any) -> str:
    """Why the service did nothing for a button, in its words for the person. "" when it doesn't say."""
    return _text(answer, "error") if isinstance(answer, dict) and answer.get("ok") is False else ""


def acknowledgement(event: dict) -> tuple[str, dict] | None:
    """The call that tells the service an event needs no second delivery."""
    if _text(event, "event_id"):
        return f"/assistant/events/{quote(event['event_id'], safe='')}/ack", {"kind": event["type"], "state": HANDLED}
    if event.get("type") == "scheduled_send_unknown" and _text(event, "notice_id"):
        return f"/assistant/scheduled_send/{quote(event['notice_id'], safe='')}/ack", {}
    return None
