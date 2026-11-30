"""Things the user handled themselves, outside Harbor.

A Before you ask card, a to-do or a Needs attention row about a conversation
leaves once the user answered that conversation on their own: a text sent in
Messages after its last incoming text, or mail sent (Gmail, Mail or a phone;
gmail_source._sync_sent) in reply to it. A reminder or calendar card leaves
once the same thing is on the user's own Reminders or Calendar. A suggestion to
contact someone leaves once sent mail shows the user wrote to them (sent_check).

Code only, no model: the cycle's next run would see the same thing, but it can
be an hour away. The sweep runs from the scheduler at most every SWEEP_EVERY_S.
A retired card is dismissed (its fingerprints suppressed, so it comes back only
when a new message changes the conversation); a reply to-do is marked done, so
the Brief shows it checked.
"""
from __future__ import annotations

import re
import time

from service.proactive import sent_check, sources

SWEEP_EVERY_S = 60.0

# Cards whose work is the reply itself: answering the thread finishes them.
_REPLY_METHODS = {"email_reply", "text_reply", "read"}
_REPLY_TITLE = re.compile(r"^\s*(?:reply|respond|answer|get back|text|email|message|write back|confirm"
                          r"|let\s+\S+(?:\s+\S+)?\s+know)\b", re.I)
# Work the answer may not finish ("Send Dana the signed form"): answering the
# thread retires its card, and the to-do stays, marked "you replied".
_DELIVER_TITLE = re.compile(r"^\s*(?:send|share|forward)\b", re.I)
_TASK_METHODS = {"add_to_day"}
# A calendar or reminder offer is finished by the user's own entry.
_SCHEDULE_METHODS = {"reminder", "calendar_event"}


def seen_entry(item: dict) -> dict | None:
    """What the sweep needs later about one mail or text item."""
    received = item.get("received_ts")
    if type(received) not in (int, float):
        return None
    if item.get("source") == "messages":
        conversation = (item.get("ref") or {}).get("conversation")
        if not conversation:
            return None
        # A group chat too: the user's own newest line in it answers it.
        return {"source": "messages", "conversation": conversation, "received_ts": float(received),
                **({"group": True} if item.get("group") else {})}
    if item.get("source") == "mail" and not item.get("critical"):
        ref = item.get("ref") or {}
        return {"source": "mail", "account": str(item.get("raw_account") or ref.get("account") or ""),
                "subject": str(ref.get("subject") or item.get("title") or ""),
                "message_id": str(ref.get("message_id") or ""), "received_ts": float(received),
                "sender": str(ref.get("to") or ""), "mentioned": sent_check.mentioned_addresses(item.get("text"))}
    return None


def _bare_address(value) -> str:
    """The address in a stored sender, whether "a@b.c" or "Name <a@b.c>"."""
    value = str(value or "").strip()
    found = re.search(r"<([^<>@\s]+@[^<>\s]+)>", value)
    return (found.group(1) if found else value if "@" in value and " " not in value else "").casefold()


def latest_sent_texts(records, acknowledged: dict[str, float] | None = None) -> dict[str, float]:
    """By conversation, the time up to which the user answered: their newest
    text, or the time up to which they acknowledged messages with a tapback.
    `acknowledged` is chat GUID -> that acknowledged-up-to time
    (imessage_tools.acknowledged_chats by default): only a like, love or emphasis
    counts, a removed one never does, and the value is the reacted-to message's
    time plus a millisecond, not when the tapback was added. So it answers an
    incoming message exactly when the reaction was to that message or a later
    one. A record's chat GUID (its 4th field) ties it to a conversation."""
    if acknowledged is None:
        from service.tools.imessage_tools import acknowledged_chats
        acknowledged = acknowledged_chats()
    latest: dict[str, float] = {}
    for record in records:
        ts, context, text = record[:3]
        if str(text).partition(":")[0].strip() == "Me" and ts > latest.get(context, float("-inf")):
            latest[context] = ts
        guid = record[3] if len(record) > 3 else ""
        reacted = acknowledged.get(guid) if isinstance(guid, str) and guid else None
        if reacted is not None and reacted > latest.get(context, float("-inf")):
            latest[context] = reacted
    return latest


def answered_refs(seen: dict[str, dict], *, texts: dict[str, float], sent: list[dict]) -> set[str]:
    """Item ids (card source refs) the user answered after their last incoming message."""
    return set(answered_times(seen, texts=texts, sent=sent))


def answered_times(seen: dict[str, dict], *, texts: dict[str, float], sent: list[dict]) -> dict[str, float]:
    """answered_refs, each with when the answer went out: the newest text in the
    conversation (for a tapback, the acknowledged message's time, the closest
    known), or the newest sent mail that answers the thread. A group's entry is
    answered only by a line or tapback reaching past its newest incoming message."""
    out: dict[str, float] = {}
    for ref, entry in seen.items():
        if entry.get("source") == "messages":
            at = texts.get(entry.get("conversation"), float("-inf"))
            if at > entry["received_ts"]:
                out[ref] = float(at)
        elif entry.get("source") == "mail" and sent:
            times = [float(row.get("ts") or 0) for row in sent
                     if sources.answered_by_sent([row], account=entry.get("account", ""),
                                                 subject=entry.get("subject", ""),
                                                 message_id=entry.get("message_id", ""),
                                                 after=entry["received_ts"],
                                                 sender=_bare_address(entry.get("sender")))]
            if times:
                out[ref] = max(times)
    return out


def _refs(record: dict) -> set[str]:
    refs = {str(s.get("ref")) for s in record.get("sources") or [] if isinstance(s, dict) and s.get("ref")}
    for fingerprint in record.get("fingerprints") or []:
        refs.add(str(fingerprint).rpartition(":")[0])
    return {r for r in refs if r}


def _reply_work(card: dict, todo: dict | None) -> bool:
    method = (card.get("action") or {}).get("method")
    return (method in _REPLY_METHODS or (todo or {}).get("kind") == "reply"
            or bool(_REPLY_TITLE.match(str(card.get("title") or ""))))


def _task_work(card: dict, todo: dict | None) -> bool:
    """A card for work beyond the answer itself (a task, a "send/share/forward")."""
    method = (card.get("action") or {}).get("method")
    return (method in _TASK_METHODS or not method
            or bool(_DELIVER_TITLE.match(str(card.get("title") or (todo or {}).get("title") or ""))))


def _retire_card_keep_todo(store, card: dict, now: float) -> None:
    """A task card whose thread the user answered: the card goes (dismissed by
    id), but its content and asks stay unsuppressed, so its to-do keeps showing."""
    with store._lock:
        store.decisions()["dismissed"][card["id"]] = now
        store._write("decisions.json")
    store.remove_card(card["id"])


# How long a to-do keeps "you replied <Day>": a weekday name stops meaning
# anything after a week, so older marks are dropped from decisions.json.
REPLIED_KEEP_S = 7 * 86400.0


def replied_todos(store, now: float | None = None) -> dict[str, float]:
    """To-do id -> when the user answered the thread it came from (the last week only)."""
    value = store._read("decisions.json").get("replied_todos")
    cutoff = (time.time() if now is None else now) - REPLIED_KEEP_S
    return {k: float(v) for k, v in value.items() if isinstance(v, (int, float)) and float(v) >= cutoff} \
        if isinstance(value, dict) else {}


def prune_replied(store, now: float | None = None) -> int:
    """Drops replied_todos marks older than REPLIED_KEEP_S (and malformed ones); returns how many."""
    cutoff = (time.time() if now is None else now) - REPLIED_KEEP_S
    with store._lock:
        data = store._read("decisions.json")
        value = data.get("replied_todos")
        if not isinstance(value, dict):
            return 0
        stale = [k for k, v in value.items() if not isinstance(v, (int, float)) or float(v) < cutoff]
        for key in stale:
            del value[key]
        if stale:
            store._write("decisions.json")
        return len(stale)


def _mark_todo_replied(store, todo_id: str, at: float, now: float | None = None) -> None:
    """Records that the user answered `todo_id`'s thread at `at` (when the answer
    went out, not when Harbor noticed it)."""
    with store._lock:
        data = store._read("decisions.json")
        if not isinstance(data.get("replied_todos"), dict):
            data["replied_todos"] = {}
        data["replied_todos"][todo_id] = at
        store._write("decisions.json")
    prune_replied(store, at if now is None else now)


def with_replied_labels(snap: dict, store=None, now: float | None = None) -> dict:
    """The Brief snapshot with "you replied <Day>" in each open replied to-do's
    due text, the line the Brief and Day rows already show ("Fri · you replied
    Tue", or the label alone). Never raises: on any doubt the snapshot is unchanged."""
    try:
        if store is None:
            from service.proactive.store import store as default_store
            store = default_store()
        when = replied_todos(store, now)
        if not when or not isinstance(snap, dict):
            return snap
        todos = []
        for todo in snap.get("todos") or []:
            at = when.get(todo.get("id")) if isinstance(todo, dict) else None
            if at is None or todo.get("done"):
                todos.append(todo)
                continue
            label = replied_label(at)
            due = str(todo.get("due_label") or "").strip()
            if label not in due:
                due = f"{due} · {label}" if due else label
            todos.append({**todo, "due_label": due})
        return {**snap, "todos": todos}
    except Exception:  # noqa: BLE001 — the label is a nicety; the Brief must load
        return snap


def replied_label(at: float) -> str:
    """ "you replied Tue" (the local day the answer went out)."""
    return "you replied " + time.strftime("%a", time.localtime(at))


def _on_own_schedule(card: dict, sched: dict) -> bool:
    if (card.get("action") or {}).get("method") not in _SCHEDULE_METHODS:
        return False
    from service.proactive import judge
    quote = " ".join(str(s.get("quote") or "") for s in card.get("sources") or [] if isinstance(s, dict))
    return judge._schedule_duplicate(f"{card.get('title') or ''} {quote}", sched)


def entry_contacted(title, seen: dict | None, sent: list[dict], *, mine=None, now: float | None = None) -> bool:
    """A record's "contact X" title, against what handled.py saw of its source."""
    seen = seen or {}
    return sent_check.already_contacted(title, received_ts=seen.get("received_ts"), sent=sent, mine=mine, now=now,
                                        subject=str(seen.get("subject") or ""), sender=str(seen.get("sender") or ""),
                                        mentioned=seen.get("mentioned") or ())


def contact_work(state: dict) -> bool:
    """Any card or to-do standing that sent mail could finish: the sweep reads
    Apple Mail's Sent list only for these."""
    return any(sent_check.contact_of(record.get("title")) is not None
               for record in (state.get("cards") or []) + (state.get("todos") or []))


def contacted_records(state: dict, seen: dict[str, dict], sent: list[dict], *, now: float | None = None) -> set[str]:
    """Ids of the cards and to-dos whose suggested contact sent mail shows is done.
    Never an alert, and never Harbor's own notices or held time."""
    if not sent:
        return set()
    mine = sent_check.own_addresses(sent)
    out = set()
    for record in (state.get("cards") or []) + (state.get("todos") or []):
        if record.get("critical") or (record.get("action") or {}).get("method") in ("undo_add", "block_time"):
            continue
        if sent_check.contact_of(record.get("title")) is None:
            continue
        for ref in _refs(record) & set(seen):
            if seen[ref].get("source") == "mail" and "sender" not in seen[ref]:
                continue                  # saved before senders were kept; the next cycle adds it
            if entry_contacted(record.get("title"), seen[ref], sent, mine=mine, now=now):
                out.add(str(record.get("id")))
                break
    return out


def retire(store, *, answered: set[str] | dict[str, float], sched: dict | None = None, now: float | None = None,
           contacted: set[str] | None = None) -> dict:
    """Dismiss cards and finish to-dos the user handled; mark their threads
    answered. `answered` may carry when each answer went out (answered_times):
    a kept to-do's "you replied <Day>" names that day, and an answer older than
    REPLIED_KEEP_S gets no label at all. Returns what changed, for the log and tests."""
    contacted = contacted or set()
    now = time.time() if now is None else now
    answered_at = dict(answered) if isinstance(answered, dict) else {}
    answered = set(answered)
    state = store.state()
    todos = {t.get("id"): t for t in state.get("todos") or []}
    done_ids = set(store.done_todos(now)) if hasattr(store, "done_todos") else set()
    retired, finished = [], []
    kept: set[str] = set()
    for card in list(state.get("cards") or []):
        method = (card.get("action") or {}).get("method")
        if method in ("undo_add", "block_time"):
            continue                      # Harbor's own "ADDED" notice, and held work time
        todo = todos.get(card.get("todo_id"))
        answered_here = bool(_refs(card) & answered)
        if answered_here and _task_work(card, todo) and card.get("id") not in contacted:
            # Answered, but the work may still be open: the card goes, the to-do stays.
            _retire_card_keep_todo(store, card, now)
            retired.append(card["id"])
            if todo and todo.get("id") not in done_ids:
                kept.add(todo["id"])
            continue
        by_reply = answered_here and _reply_work(card, todo)
        if by_reply or card.get("id") in contacted or (sched and _on_own_schedule(card, sched)):
            store.dismiss_card(card, now)
            retired.append(card["id"])
            if todo and todo.get("id") not in done_ids:
                store.set_todo_done(todo, True, now)
                done_ids.add(todo["id"])
                finished.append(todo["id"])
    for todo in todos.values():
        if todo.get("id") in done_ids or todo.get("source") not in ("mail", "messages"):
            continue
        title = str(todo.get("title") or "")
        reply = (todo.get("kind") == "reply" or bool(_REPLY_TITLE.match(title))) and not _DELIVER_TITLE.match(title)
        if (reply and _refs(todo) & answered) or todo.get("id") in contacted:
            store.set_todo_done(todo, True, now)
            done_ids.add(todo["id"])
            finished.append(todo["id"])
        elif _refs(todo) & answered:
            kept.add(todo["id"])
    marked_todos = []
    if kept:
        already = replied_todos(store, now)
        for todo_id in sorted(kept - done_ids):
            if todo_id in already:
                continue
            times = [answered_at[r] for r in _refs(todos.get(todo_id) or {}) if r in answered_at]
            at = min(max(times), now) if times else now
            if at < now - REPLIED_KEEP_S:
                continue                  # answered over a week ago: no "you replied" at all
            _mark_todo_replied(store, todo_id, at, now)
            marked_todos.append(todo_id)
    threads = state.get("threads") or []
    marked = [t["id"] for t in threads if t.get("id", "").removeprefix("thread:") in answered and not t.get("replied")]
    if marked:
        with store._lock:
            fresh = store.state()
            fresh["threads"] = [{**t, "replied": True, "needs_reply": False, "handled": True}
                                if t.get("id") in marked else t for t in fresh.get("threads") or []]
            store._write("state.json")
    return {"cards": retired, "todos": finished, "threads": marked, "replied": marked_todos}


def _same_handle(a, b) -> bool:
    """One Messages handle against another: an address exactly (case aside),
    a phone number by its last ten digits."""
    a, b = str(a or "").strip().casefold(), str(b or "").strip().casefold()
    if not a or not b:
        return False
    if "@" in a or "@" in b:
        return a == b
    da, db = re.sub(r"\D", "", a), re.sub(r"\D", "", b)
    return len(da) >= 7 and da[-10:] == db[-10:]


def conversations_with(handle, records=None) -> set[str]:
    """The cached conversations whose incoming messages came from `handle`."""
    if records is None:
        records = sources.text_records()
    return {str(r[1]) for r in records
            if len(r) > 6 and r[1] and _same_handle(r[6], handle)}


def mark_sent_reply(*, kind: str, message_id: str = "", account: str = "", subject: str = "",
                    to=(), conversation: str = "", handle: str = "", store=None,
                    now: float | None = None, records=None, publish: bool = True) -> dict:
    """Bookkeeping after a VERIFIED send only (a receipt that names the approved
    recipient): the answered thread is marked replied, its reply cards are
    dismissed (which suppresses their asks) and the app is told to refresh.

    kind "mail": the thread is found as the sweep would find it, from a sent row
    built from the receipt (in_reply_to = message_id, the same subject and
    account, the same recipients). kind "text": `conversation`, or every cached
    conversation with `handle`. Never fatal: a failure leaves the next sweep to
    find the sent message itself."""
    try:
        from service.proactive.store import store as default_store
        store = store or default_store()
        now = time.time() if now is None else now
        seen = store.state().get("seen") or {}
        texts: dict[str, float] = {}
        sent: list[dict] = []
        if kind == "mail":
            recipients = [to] if isinstance(to, str) else [str(t) for t in to or ()]
            sent = [{"ts": now, "to": recipients, "subject": str(subject or ""),
                     "in_reply_to": str(message_id or ""), "account": str(account or "")}]
        elif kind == "text":
            chats = {conversation} if conversation else conversations_with(handle, records) if handle else set()
            texts = {chat: now for chat in chats if chat}
        else:
            return {"cards": [], "todos": [], "threads": [], "replied": []}
        answered = answered_times(seen, texts=texts, sent=sent)
        changed = retire(store, answered=answered, now=now)
        if publish and any(changed.values()):
            from service.assistant.hub import hub
            hub.publish_sync({"type": "changed"})
        return changed
    except Exception:  # noqa: BLE001 — bookkeeping never turns a sent reply into an error
        return {"cards": [], "todos": [], "threads": [], "replied": []}


async def mark_sent_reply_async(**where) -> dict:
    """mark_sent_reply for a send path running on the event loop: the bookkeeping
    (reading the message cache and the Brief's state, writing it) runs in a worker
    thread, and the "changed" event is published back on the loop, where the hub's
    queues live. Never raises."""
    import asyncio
    empty = {"cards": [], "todos": [], "threads": [], "replied": []}
    try:
        changed = await asyncio.to_thread(mark_sent_reply, **{**where, "publish": False})
        if any(changed.values()):
            from service.assistant.hub import hub
            hub.publish_sync({"type": "changed"})
        return changed
    except Exception:  # noqa: BLE001 — bookkeeping never turns a sent reply into an error
        return empty


_last_sweep = 0.0


def sweep(store=None, *, now: float | None = None, texts=None, sent=None, sched=None) -> dict:
    """Read what the user sent and retire what it handled. Never fatal."""
    from service.proactive.store import store as default_store
    store = store or default_store()
    now = time.time() if now is None else now
    seen = store.state().get("seen") or {}
    if texts is None:
        texts = latest_sent_texts(sources.text_records())
    if sent is None:
        sent = sources.sent_rows() + sources.cached_native_sent()
    answered = answered_times(seen, texts=texts, sent=sent)
    contacted = contacted_records(store.state(), seen, sent, now=now)
    return retire(store, answered=answered, sched=sched, now=now, contacted=contacted)


def due(now: float | None = None) -> bool:
    now = time.time() if now is None else now
    return now - _last_sweep >= SWEEP_EVERY_S


def mark_swept(now: float | None = None) -> None:
    global _last_sweep
    _last_sweep = time.time() if now is None else now
