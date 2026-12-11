"""Text me: Harbor sends a short iMessage or SMS to the person's own phone for a few things.

The Mac notification is still the main alert. A text is for when the person is away from the
Mac: it reaches their phone through Messages, the same bridge every Harbor send uses
(outbox.request("send_message")). Off until the person turns it on in Settings ▸ Brief and
names the number or iMessage address texts go to.

What can be texted (each its own switch, all inside the one main switch):
- "reminders": a reminder of the person's own coming due (reminders._STAGES "due");
- "deadlines": an exam or assignment three hours out ("T-3h");
- "events": a meeting or event about to start ("T-30m", or "T-10m" when it was added late);
- "urgent": the few mail and texts urgent_notice announces (a fraud check, a new sign-in ...).
At most one text per item (a meeting's T-30m and T-10m are one item).

IMPORTANT rules:
- The recipient is only ever the handle the person typed in Settings. The final gate, right
  before the bridge, re-reads the settings and refuses any other recipient, a switched-off
  feature or kind, View-only mode, a policy DENY and an app that is not connected.
- The words are built by code: a fixed lead-in, the item's title (no links, held to a length)
  and a time phrase. Never a message's own words, a code or a link.
- Claim once: an item is marked "sending" before the bridge is called, and a result that is
  not a clear success or a clear "nothing was attempted" is recorded as "unknown" and never
  sent again. A restart turns a leftover "sending" into "unknown". A send Messages itself
  reports as Not Delivered (or that this Mac can't send by SMS) is "not_sent", never "sent".
- At most DAILY_CAP texts in any 24 hours; past that the Mac notification is the only alert.
- A text that could not go before its item expired is dropped, never sent late.
- Never raises into its callers: a text is a courtesy, the Mac notification is the record.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import threading
import time
from pathlib import Path

from service import hostplatform, paths

log = logging.getLogger(__name__)

KINDS = ("reminders", "deadlines", "events", "urgent")
DEFAULT_KINDS = {"reminders": True, "deadlines": True, "events": False, "urgent": True}
DAILY_CAP = 12
TITLE_MAX = 80
URGENT_TTL_S = 2 * 3600
TEST_TTL_S = 5 * 60
_KEEP_S = 14 * 86400
_QUEUE_MAX = 200

# reminders._STAGES label -> the switch that covers it, per commitment kind.
_STAGE_KIND = {
    ("reminder", "due"): "reminders",
    ("exam", "T-3h"): "deadlines",
    ("assignment", "T-3h"): "deadlines",
    ("meeting", "T-30m"): "events",
    ("meeting", "T-10m"): "events",
    ("event", "T-30m"): "events",
    ("event", "T-10m"): "events",
}

_PHONE = re.compile(r"\+?[0-9]{7,15}")
_EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,}")
_LINK = re.compile(r"(?:https?://|www\.)\S+", re.I)
# A bare domain ("bit.ly/abc", "secure.example-bank.net"): Messages makes it tappable too, and a
# calendar invite's sender chooses its title: ending, letters and dots included. A dotted word goes
# - when it ends like a common domain ("report.pdf" and "Node.js" stay), with whatever port,
#   path, query or fragment follows it;
# - whatever its ending, when a /path or a ?query follows, a :port before it allowed
#   ("Node.js/React" and "notes.txt/old" stay: a file type); on a name of three parts or more, a
#   #fragment or a lone :port is enough.
# Its labels may be in any script ("münchen-bank.de", or one Cyrillic letter in a Latin name), and
# its dots full-width (U+3002, U+FF0E, U+FF61) between Latin letters. A run of dots before it
# ("Details...bit.ly") does not shield it. An email address stays; one followed by a path or a
# port is a web address with a user part ("login@evil.example/claim") and goes.
_LINK_ENDINGS = (
    "com|net|org|edu|gov|io|co|ly|me|us|uk|ru|cn|cc|tk|info|biz|xyz|top|link|click|site|online"
    "|shop|club|icu|de|fr|ca|in|to|gl|tv|gg|app|dev|ai|page|store|support|vip|xn--[a-z0-9-]+")
_FILE_ENDINGS = "js|jsx|ts|tsx|json|pdf|txt|html?|csv|png|jpe?g|gif|docx|xlsx|pptx"
_DOMAIN_LABEL = r"\w(?:[\w-]*\w)?"
_DOMAIN_DOT = r"(?:\.|(?<=[a-z0-9])[\u3002\uff0e\uff61](?=[a-z0-9]))"
# A common ending; Japanese, Chinese and Korean run on with no space ("shop.comへ").
_COMMON_HOST = (rf"{_DOMAIN_LABEL}(?:{_DOMAIN_DOT}{_DOMAIN_LABEL})*{_DOMAIN_DOT}(?:{_LINK_ENDINGS})"
                r"(?:(?=[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af])|(?![\w@-]))")
# Any ending: Latin letters, or another script's after a letter ("пример.рф", not "1.会議").
_ANY_ENDING = (rf"(?!(?:{_FILE_ENDINGS})(?![\w-]))"
               r"(?:[a-z][a-z0-9-]*|(?<=[^\W\d_]\.)[^\W\d_\x00-\u024f\u1e00-\u1eff][\w-]*)")
_ANY_HOST = rf"{_DOMAIN_LABEL}(?:\.{_DOMAIN_LABEL})*\.{_ANY_ENDING}"
_LONG_HOST = rf"{_DOMAIN_LABEL}(?:\.{_DOMAIN_LABEL})+\.{_ANY_ENDING}"
_PORT = r":\d{2,5}\b(?![:.,]\d)"
_PATH = rf"(?:{_PORT})?(?:/|\?(?=[\w%=&/~+-])|#!?/)\S*"
_LONE = rf"(?:(?:{_PORT})?#(?=[^\W\d_])\S*|:\d{{3,5}}\b(?![:.,]\d))"
_HOST_END = r"(?:(?<=\w\w)\.)?"           # a common ending's trailing dot: "user@example.com./pay"
# On any other ending, a dot after the name is its trailing dot ("example.company./claim") only
# when the name has a part of seven characters or more and ends in three letters or more. An
# abbreviation's closing dot is not one: its pieces are shorter ("B.Sc./M.Sc.", "Ref.Nr./Datum",
# "Dr.rer.nat./Dr.med.", "Dipl.Inform./M.Sc.").
_ROOT_DOT = r"(?<=[^\W\d_]{3})\."
# The seven-character part is looked for inside the name only (its labels and the single dots
# between them), so a hostile run of dots ("..a..a", "-.a-.a") is not read again from every letter.
_LONG_PART = r"(?=(?:[\w-]|(?<=\w)\.(?=\w))*?[\w-]{7})"
_ANY_TAILED = (rf"(?:{_LONG_PART}(?:{_ANY_HOST}{_ROOT_DOT}{_PATH}|{_LONG_HOST}{_ROOT_DOT}{_LONE})"
               rf"|{_ANY_HOST}{_PATH}|{_LONG_HOST}{_LONE})")
# Not inside a word, nor after an address's "@" or a dotted word's dot.
_HOST_START = r"(?<![\w-])(?<!\S@)(?<!\w\.)(?<![a-z0-9][\u3002\uff0e\uff61])"
_BARE_LINK = re.compile(
    rf"{_HOST_START}{_COMMON_HOST}(?:\.?(?:{_PORT})?[/?#]\S*|\.?{_PORT})?"
    rf"|{_HOST_START}{_ANY_TAILED}"
    rf"|(?<!\S)[^\s@]*@(?=[^\s@]*(?!\S))"      # a user part, and no second address after it
    rf"(?:{_COMMON_HOST}{_HOST_END}(?:{_PATH}|{_LONE})|{_ANY_TAILED})", re.I)
_APPLE_ID_DOMAINS = ("icloud.com", "me.com", "mac.com")

_lock = threading.Lock()


# --- the handle -----------------------------------------------------------------------------

def normalize_handle(value) -> str:
    """A phone number ("+1 (555) 010-0199" -> "+15550100199") or an email address (lower-cased).
    Raises ValueError for anything else."""
    if not isinstance(value, str):
        raise ValueError("Type a phone number" if hostplatform.IS_LINUX else
                         "Type a phone number or an iMessage email address")
    text = value.strip()
    if "@" in text and hostplatform.IS_LINUX:
        raise ValueError("Texts from this computer go to a phone number")
    if "@" in text:
        if len(text) > 254 or not _EMAIL.fullmatch(text):
            raise ValueError("That email address doesn't look right")
        return text.casefold()
    compact = re.sub(r"[\s().\-]", "", text)
    if not _PHONE.fullmatch(compact):
        raise ValueError("That phone number doesn't look right")
    return compact


def suggested_handle() -> str:
    """The person's Apple ID address from their Mail accounts, if Harbor has one. Only a
    suggestion: nothing is texted until the person saves a handle themselves."""
    if hostplatform.IS_LINUX:
        return ""           # an address can't be texted through a phone
    try:
        from service.memory.identity import user_emails
        emails = [str(e).casefold() for e in user_emails() or []]
    except Exception:  # noqa: BLE001
        return ""
    return next((e for e in emails if e.rsplit("@", 1)[-1] in _APPLE_ID_DOMAINS), "")


# --- files ----------------------------------------------------------------------------------

def _dir() -> Path:
    return paths.moe_dir() / "text_me"


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(path: Path, value: dict) -> None:
    """Atomic and owner-only."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(value, handle)
    tmp.replace(path)


# --- settings -------------------------------------------------------------------------------

def settings() -> dict:
    """{"enabled", "handle", "kinds"}. Off unless the file holds a real JSON true and a handle
    that still normalizes."""
    raw = _read(_dir() / "settings.json")
    try:
        handle = normalize_handle(raw.get("handle")) if raw.get("handle") else ""
    except ValueError:
        handle = ""
    stored = raw.get("kinds") if isinstance(raw.get("kinds"), dict) else {}
    kinds = {k: stored[k] if type(stored.get(k)) is bool else DEFAULT_KINDS[k] for k in KINDS}
    return {"enabled": raw.get("enabled") is True and bool(handle) and not unavailable(), "handle": handle, "kinds": kinds}


def unavailable() -> str:
    """Linux: why no text can go out (no phone is connected), else "". Always "" on a Mac."""
    if not hostplatform.IS_LINUX:
        return ""
    from service.providers.messages import source
    return source.why_not()


def save(*, enabled: bool, handle: str, kinds: dict | None = None) -> dict:
    """The Settings write. Turning it on needs a handle; an empty handle with enabled=False
    clears it."""
    if type(enabled) is not bool:
        raise ValueError("enabled must be true or false")
    handle = normalize_handle(handle) if (handle or "").strip() else ""
    if enabled and not handle:
        raise ValueError("Type the number texts should go to" if hostplatform.IS_LINUX else
                         "Type the number or iMessage address texts should go to")
    if enabled and (why := unavailable()):
        raise ValueError(why)
    current = settings()["kinds"]
    for key, value in (kinds or {}).items():
        if key not in KINDS or type(value) is not bool:
            raise ValueError(f"unknown or non-boolean kind: {key}")
        current[key] = value
    with _lock:
        _write(_dir() / "settings.json", {"enabled": enabled, "handle": handle, "kinds": current})
    return settings()


def status(now: float | None = None) -> dict:
    """For Settings: the switches, a suggested handle, today's count and what became of the
    newest test text (by its key, so Send test can say why it didn't go). No item titles."""
    now = time.time() if now is None else now
    state = settings()
    with _lock:
        queue = _load_queue()
    sent = _recent(queue, now)
    done = [e for e in queue.values() if e.get("done_at")]
    last = max(done, key=lambda e: float(e["done_at"]), default={})
    tests = [(k, e) for k, e in queue.items() if e.get("kind") == "test"]
    test_key, test = max(tests, key=lambda kv: float(kv[1].get("queued_at") or 0), default=("", {}))
    last_test = {"key": test_key, "state": test.get("state"), "reason": test.get("reason") or ""} if test_key else None
    linux = {"unavailable": unavailable()} if hostplatform.IS_LINUX else {}
    return {**state, **linux, "suggested_handle": suggested_handle(), "sent_today": len(sent),
            "daily_cap": DAILY_CAP, "last_result": last.get("state"), "last_reason": last.get("reason") or "",
            "last_test": last_test}


# --- the queue ------------------------------------------------------------------------------
# key -> {"kind", "text", "expires_at", "state": pending|sending|sent|not_sent|unknown|skipped,
#         "reason", "queued_at", "done_at"}

def _queue_path() -> Path:
    return _dir() / "queue.json"


def _load_queue() -> dict:
    data = _read(_queue_path()).get("items")
    return {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def _save_queue(queue: dict, now: float) -> None:
    keep = {k: v for k, v in queue.items()
            if v.get("state") in ("pending", "sending") or now - float(v.get("done_at") or now) < _KEEP_S}
    if len(keep) > _QUEUE_MAX:
        newest = sorted(keep, key=lambda k: -float(keep[k].get("queued_at") or 0))[:_QUEUE_MAX]
        keep = {k: keep[k] for k in newest}
    _write(_queue_path(), {"items": keep})


def _recent(queue: dict, now: float) -> list[dict]:
    """The texts that count toward DAILY_CAP: sent, or possibly sent, in the last 24 hours.
    Settings shows this same count."""
    return [e for e in queue.values()
            if e.get("state") in ("sent", "unknown", "sending")
            and now - float(e.get("done_at") or e.get("claimed_at") or 0) < 86400]


def _finish(queue: dict, key: str, state: str, reason: str, now: float) -> None:
    entry = queue.get(key)
    if entry is not None:
        entry.update(state=state, reason=reason, done_at=now)


def recover(now: float | None = None) -> None:
    """At startup: a text left "sending" by a crash may have gone. Never send it again."""
    now = time.time() if now is None else now
    try:
        with _lock:
            queue = _load_queue()
            changed = False
            for key, entry in queue.items():
                if entry.get("state") == "sending":
                    _finish(queue, key, "unknown", "Harbor stopped while sending", now)
                    changed = True
            if changed:
                _save_queue(queue, now)
    except Exception:  # noqa: BLE001
        log.warning("text me: recovery failed", exc_info=True)


def _clean_title(value) -> str:
    from service.proactive import guard
    text = _BARE_LINK.sub("", _LINK.sub("", str(value or "")))
    return guard.clean_title(text, TITLE_MAX)


def reminder_text(note: dict) -> tuple[str, str] | None:
    """(switch kind, words) for a reminder event the scheduler published, else None."""
    if not isinstance(note, dict) or note.get("type") != "reminder":
        return None
    kind = _STAGE_KIND.get((note.get("kind"), note.get("stage")))
    title = _clean_title(note.get("title"))
    if kind is None or not title:
        return None
    if kind == "reminders":
        return kind, f"Harbor reminder: {title}"
    return kind, _lead_words(title, _lead(note), str(note.get("when_label") or "").strip())


def _lead(note: dict) -> str:
    return "is due" if note.get("kind") == "assignment" else "starts"


def _lead_words(title: str, lead: str, when_label: str) -> str:
    if when_label and when_label != "now":
        return f"Harbor: {title} {lead} {when_label}"
    return f"Harbor: {title} " + ("is due now" if lead == "is due" else "is starting now")


def _words(entry: dict, now: float) -> str:
    """The words as of sending: a lead-time text held back by a missing app says how long is
    left now ("starts in 5 min"), not when it was queued."""
    when, lead, title = entry.get("when_ts"), entry.get("lead"), entry.get("title")
    if lead in ("starts", "is due") and isinstance(title, str) and title \
            and isinstance(when, (int, float)) and not isinstance(when, bool):
        from service.assistant.reminders import _humanize
        return _lead_words(title, lead, _humanize(float(when) - now))
    return str(entry.get("text") or "")


def _offer(key: str, kind: str, text: str, expires_at: float, now: float, *, item: str | None = None,
           extra: dict | None = None) -> bool:
    """Queue one text unless it is switched off or this item already has one queued or sent.
    A text that was skipped (the daily limit, an absent app) or that Messages did not send
    (not_sent) does not stop a later stage of the same item; one that may have gone does."""
    state = settings()
    if not (state["enabled"] and state["kinds"].get(kind)):
        return False
    with _lock:
        queue = _load_queue()
        if key in queue:
            return False
        if item and any(e.get("item") == item and e.get("state") not in ("skipped", "not_sent")
               for e in queue.values()):
            return False
        queue[key] = {"kind": kind, "text": text, "expires_at": float(expires_at), "state": "pending",
                      "queued_at": now, **({"item": item} if item else {}), **(extra or {})}
        _save_queue(queue, now)
    return True


def offer_reminder(note: dict, now: float | None = None) -> bool:
    """The scheduler's hook, for each reminder event it published. Never raises."""
    now = time.time() if now is None else now
    try:
        built = reminder_text(note)
        if built is None:
            return False
        kind, text = built
        when = note.get("when_ts")
        if not isinstance(when, (int, float)) or isinstance(when, bool):
            return False
        # One text per item: a meeting's T-30m and T-10m are one item, two stages.
        item = "reminder:" + hashlib.sha256(
            f"{note.get('commitment_id')}|{int(when // 60)}|{kind}".encode()).hexdigest()[:24]
        key = f"{item}:{note.get('stage')}"
        expires = note.get("expires_at")
        expires = float(expires) if isinstance(expires, (int, float)) and not isinstance(expires, bool) else when + 120
        extra = None if kind == "reminders" else {
            "when_ts": float(when), "lead": _lead(note), "title": _clean_title(note.get("title"))}
        return _offer(key, kind, text, expires, now, item=item, extra=extra)
    except Exception:  # noqa: BLE001
        log.warning("text me: reminder offer failed", exc_info=True)
        return False


def offer_urgent(notice_key: str, words: str, now: float | None = None) -> bool:
    """urgent_notice's hook, after it published a notice. `words` is its code-built sentence.
    Never raises."""
    now = time.time() if now is None else now
    try:
        text = _clean_title(words)
        if not notice_key or not text:
            return False
        return _offer("urgent:" + str(notice_key), "urgent", f"Harbor: {text}", now + URGENT_TTL_S, now)
    except Exception:  # noqa: BLE001
        log.warning("text me: urgent offer failed", exc_info=True)
        return False


def offer_test(now: float | None = None) -> str:
    """Settings' "Send a test text". Queued like any other, so it passes the same gates.
    Returns its key (status()["last_test"] reports it), or "" when Text me is off."""
    now = time.time() if now is None else now
    state = settings()
    if not state["enabled"]:
        return ""
    key = "test:" + str(int(now * 1000))
    with _lock:
        queue = _load_queue()
        queue[key] = {"kind": "test", "text": "Harbor: this is a test. Reminders you chose will be texted here.",
                      "expires_at": now + TEST_TTL_S, "state": "pending", "queued_at": now}
        _save_queue(queue, now)
    return key


# --- sending --------------------------------------------------------------------------------

def _policy_allows(handle: str, text: str) -> bool:
    """The safety policy still lets Harbor send a message to the person themselves. View-only
    is a DENY. CONFIRM is answered by the person's own Settings choice, not a tool grant."""
    from service.safety import Decision, Tier, decide
    try:
        decision = decide("messages_send", {"to": handle, "text": text, "confirmed_self_send": True},
                          tool="send_message")
        return (isinstance(decision, Decision) and isinstance(decision.tier, Tier)
                and decision.tier in {Tier.ALLOW, Tier.CONFIRM})
    except Exception:  # noqa: BLE001
        return False


def _read_only() -> bool:
    from service.safety import read_only
    try:
        return bool(read_only())
    except Exception:  # noqa: BLE001 — unknown: treat as View-only
        return True


async def _app_connected(grace: float | None = None) -> bool:
    if hostplatform.IS_LINUX:
        from service.providers.messages import source
        return await source.can_text_now()
    from service.assistant.outbox import app_connected
    return await app_connected(grace)


async def _bridge(payload: dict) -> dict:
    from service.assistant.outbox import request
    return await request("send_message", payload)


def _admitted(entry: dict, handle: str) -> bool:
    """The final gate, re-read right before the bridge."""
    fresh = settings()
    kind = entry.get("kind")
    return (fresh["enabled"] is True and fresh["handle"] == handle and bool(handle)
            and (kind == "test" or fresh["kinds"].get(kind) is True)
            and not _read_only() and _policy_allows(handle, str(entry.get("text") or "")))


async def flush(now: float | None = None, *, bridge=None, connected=None) -> list[str]:
    """Send what is pending, oldest first. Returns the keys sent. `bridge` and `connected` are
    for tests."""
    bridge = bridge or _bridge
    connected = connected or _app_connected
    clock = (lambda: now) if now is not None else time.time
    state = settings()
    with _lock:
        queue = _load_queue()
        pending = sorted((k for k, v in queue.items() if v.get("state") == "pending"),
                         key=lambda k: float(queue[k].get("queued_at") or 0))
        if not pending:
            return []
        t = clock()
        for key in list(pending):
            entry = queue[key]
            reason = None
            if not state["enabled"]:
                reason = "Text me is off"
            elif entry.get("kind") != "test" and not state["kinds"].get(entry.get("kind")):
                reason = "This kind of text is off"
            elif t > float(entry.get("expires_at") or 0):
                reason = "Too late to be useful"
            if reason:
                _finish(queue, key, "skipped", reason, t)
                pending.remove(key)
        _save_queue(queue, t)
    if not pending or not await connected():
        return []                       # the app is not there: try again next tick, until expiry
    handle = state["handle"]
    sent: list[str] = []
    for key in pending:
        t = clock()
        with _lock:
            queue = _load_queue()
            entry = queue.get(key)
            if entry is None or entry.get("state") != "pending":
                continue
            if len(_recent(queue, t)) >= DAILY_CAP:
                _finish(queue, key, "skipped", "Daily text limit reached", t)
                _save_queue(queue, t)
                continue
            if not _admitted(entry, handle):
                _finish(queue, key, "skipped", "Not allowed now", t)
                _save_queue(queue, t)
                continue
            text = _words(entry, t)
            entry.update(state="sending", claimed_at=t, text=text)
            _save_queue(queue, t)
        try:
            result = await bridge({"to": handle, "text": text})
        except Exception:  # noqa: BLE001
            log.warning("text me: bridge failed", exc_info=True)
            result = {}
        result = result if isinstance(result, dict) else {}
        ok = result.get("ok") is True and result.get("status", "succeeded") == "succeeded"
        not_started = (result.get("ok") is False and result.get("status") == "not_attempted"
                       and result.get("dispatch_started") is False)
        if not ok and not_started and not await connected(0):
            # The app went away before anything was published: nothing went, the next tick tries.
            with _lock:
                queue = _load_queue()
                if key in queue:
                    queue[key]["state"] = "pending"
                    queue[key].pop("claimed_at", None)
                    _save_queue(queue, clock())
            break
        t = clock()
        with _lock:
            queue = _load_queue()
            if key not in queue:
                continue
            # The app reads the text back from Messages' own store: an accepted send that
            # Messages marked Not Delivered, or a Mac with no SMS account, did not reach the phone.
            delivery = result.get("delivery")
            if ok and delivery == "failed":
                _finish(queue, key, "not_sent", "Your phone shows it as not sent" if hostplatform.IS_LINUX
                        else "Messages shows it as Not Delivered", t)
            elif ok and delivery == "no_sms_account":
                _finish(queue, key, "not_sent", "This Mac can't send SMS texts", t)
            elif ok and delivery == "uncertain":
                _finish(queue, key, "unknown", "Sending was not confirmed", t)
            elif ok and delivery in (None, "delivered", "sent"):
                _finish(queue, key, "sent", "", t)
                sent.append(key)
            elif ok:
                # Messages never showed it as sent (still unsent, or not seen): not a clear success.
                _finish(queue, key, "unknown", "Sending was not confirmed", t)
            elif not_started:
                _finish(queue, key, "not_sent", str(result.get("error") or ("It was not sent" if hostplatform.IS_LINUX
                                                                          else "Messages did not send it"))[:200], t)
            else:
                _finish(queue, key, "unknown", "Sending was not confirmed", t)
            _save_queue(queue, t)
    return sent


_task: asyncio.Task | None = None


def start_flush() -> asyncio.Task | None:
    """The scheduler's tick: one background pass at a time, so a hung Messages never holds up
    reminders. Nothing is started while there is nothing pending."""
    global _task
    if _task is not None and not _task.done():
        return None
    try:
        with _lock:
            if not any(v.get("state") == "pending" for v in _load_queue().values()):
                return None
    except Exception:  # noqa: BLE001
        return None
    _task = asyncio.get_running_loop().create_task(_flush_quietly())
    return _task


async def _flush_quietly() -> None:
    try:
        await flush()
    except Exception:  # noqa: BLE001 — the next tick tries again
        log.warning("text me: flush failed", exc_info=True)
