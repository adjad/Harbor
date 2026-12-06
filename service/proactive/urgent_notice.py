"""One quiet notification for the few mail and texts that cannot wait for the Brief.

The Brief shows everything else when the person opens it. Only these get a notification:

- a critical account alert the sources layer already classifies (email_tools.critical_account_mail):
  a fraud check, a new sign-in or other security alert, a travel change, a legal notice, a home or
  utility notice;
- recalled organization mail (`recall == "notice"`) of those same classes;
- an automated text kept as important (`automated` + `important`) that asks about a charge or
  for a YES/NO reply.

Never a person waiting on a reply, an FYI thread, a newsletter, a deadline (it has its own flow),
junk, a withheld or sensitive reading, or anything the person answered or cleared.

Rules:
- Once per item, keyed by its stable ask (stable.ask_key: item id + newest incoming message),
  remembered in urgent_notice.json beside the proactive store's files and as the hub event's
  dedupe key, so a restart never repeats one.
- Only what arrived since the previous completed cycle: the first cycle after install, or after
  a gap over LONG_GAP_S, only records what is there.
- Quiet hours hold a notice (it goes out at the first cycle after they end, if the item is still
  there, unanswered and not cleared); at most DAILY_CAP in any 24 hours, at least SPACING_S apart
  (a notice that must wait for the gap is held too; one past the cap is dropped: the Brief has it).
- The words are a sentence built by code from the alert's class and its sender, never the
  message's own words, a code or a link.
- Mail suggestions set to Off or Record only turns these off too.
- A published notice is also offered to text_me (Settings ▸ Brief ▸ Text me), which texts it to
  the person's phone only when they turned that on.
- Never raises: a notification is a courtesy, the Brief is the record.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import traceback
from pathlib import Path

from service.proactive import guard, stable, triage

EVENT = "urgent_notice"
FILE = "urgent_notice.json"
DAILY_CAP = 3
SPACING_S = 10 * 60
# A previous cycle older than this: the mail and texts since are a backlog, not news.
LONG_GAP_S = 3 * 3600
# Nothing new is announced about a message older than this; a held one waits at most HELD_MAX_S
# (a night of quiet hours) from when it was first held.
FRESH_S = 6 * 3600
HELD_MAX_S = 18 * 3600
_KEEP_S = 14 * 86400
_SEEN_MAX = 500

# The critical-mail classes that are announced (email_tools._CRITICAL_PHRASE keys). Not a
# repository's vulnerability alert, a failed subscription payment or a patient-portal message:
# the Brief shows those as usual.
MAIL_CLASSES = frozenset({"exposed_secret", "new_sign_in", "security_alert", "login_change", "breach",
                          "account_locked", "two_factor", "fraud_alert", "travel_change", "legal_notice",
                          "housing_notice"})
# Recalled organization mail is announced only for these.
_NOTICE_CLASSES = ("fraud_alert", "travel_change", "legal_notice", "housing_notice")
# A text asking about a charge, or for a YES/NO reply.
_CHARGE = re.compile(
    r"\bfraud\b|\bdid you (?:just )?(?:use|make|authori[sz]e|attempt)\b|\bwas this you\b|"
    r"\b(?:suspicious|unusual|fraudulent|unauthori[sz]ed)\b[^.!?\n]{0,40}\b(?:activity|charges?|transactions?|purchases?)\b|"
    r"\bconfirm (?:this|a|your recent) (?:transaction|purchase|charge)\b", re.I)
_YES_NO = re.compile(r"\breply\s+(?:yes|y)\b[^.!?\n]{0,40}\b(?:no|n)\b", re.I)
_TEXT_SENTENCE = {"charge": "asked about a charge on your account — review",
                  "yes_no": "asked for a YES or NO reply — review"}


def _mail_class_of_title(title: str) -> str | None:
    """A critical alert's class, read back from the fixed title critical_mail_title built."""
    from service.tools.email_tools import _CRITICAL_PHRASE
    for kind, phrase in _CRITICAL_PHRASE.items():
        if " " + phrase.split("{where}")[0] in title:
            return kind
    return None


def _notice_class(item: dict) -> str | None:
    """The class of recalled mail, read from its subject and its own quoted lines. Recalled
    mail is bulk mail: a subject that borrows a notice's words for a promotion, a podcast or
    a subscription (email_tools.life_mail_promo) is no notice."""
    from service.tools.email_tools import _CRITICAL_LIFE_MAIL, life_mail_promo
    words = "\n".join([str(item.get("title") or "")] + [str(x) for x in (item.get("lines") or [])[:6]])[:1200]
    kind = next((k for k, pattern in _CRITICAL_LIFE_MAIL if pattern.search(words)), None)
    if kind in _NOTICE_CLASSES:
        return None if life_mail_promo(kind, str(item.get("title") or "")) else kind
    return "fraud_alert" if _CHARGE.search(words) else None


def _text_reason(item: dict) -> str | None:
    """"charge" or "yes_no" from the lines since the person last wrote (else the newest);
    never a one-time code."""
    from service.tools.imessage_tools import _OTP_MESSAGE
    lines = [str(x) for x in item.get("pending") or [] if str(x).strip()] or \
        [str(x) for x in (item.get("lines") or [])[-1:]]
    reason = None
    for line in lines:
        if _OTP_MESSAGE.search(line):
            return None
        if _CHARGE.search(line):
            reason = "charge"
        elif reason is None and _YES_NO.search(line):
            reason = "yes_no"
    return reason


def qualifies(item: dict, result: dict | None) -> str | None:
    """The notification's sentence when this item is one of the few that cannot wait, else
    None. Pure: reads only the item and its triage reading."""
    if not isinstance(item, dict) or item.get("source") not in ("mail", "messages"):
        return None
    if isinstance(result, dict) and (result.get("junk") or result.get("sensitive")):
        return None
    if item.get("junk"):                 # mail from the Junk mailbox (sources.mail_rows): never announced
        return None
    if item.get("replied") or item.get("group"):
        return None
    if item["source"] == "mail" and item.get("critical"):
        # Its fixed title carries only the sender's organisation and the alert's class, so an
        # alert about a leaked secret is announced in those words and nothing else.
        title = guard.clean_title(item.get("title"), 90)
        return title if title and _mail_class_of_title(title) in MAIL_CLASSES else None
    if item.get("person", True) or item.get("secret") or triage.withheld(item):
        return None
    if item["source"] == "mail":
        if item.get("recall") != "notice" or item.get("digest"):
            return None
        kind = _notice_class(item)
        if kind is None:
            return None
        from service.tools.email_tools import critical_mail_title
        ref = item.get("ref") or {}
        return guard.clean_title(critical_mail_title(
            {"sender": str(item.get("who") or ""), "sender_address": str(ref.get("to") or ""), "subject": ""},
            kind), 90) or None
    if not (item.get("automated") and item.get("important")):
        return None
    reason = _text_reason(item)
    who = guard.clean_title(item.get("who"), 40)
    return f"{who} {_TEXT_SENTENCE[reason]}" if reason and who else None


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()[:24]


def _gone(item: dict, ask: str, suppressed: set[str], cleared_asks: set[str]) -> bool:
    """Answered or cleared: a dismissed or fired card, a done to-do, a cleared row."""
    return (ask in suppressed or ask in cleared_asks
            or f"{item.get('id')}:{item.get('hash')}" in suppressed)


def _path(store) -> Path:
    base = getattr(store, "base", None)
    if base is None:
        from service.proactive.store import base_dir
        base = base_dir()
    return Path(base) / FILE


def _load(path: Path) -> dict | None:
    """{} for no file or a damaged one (a fresh baseline: nothing fires); None when it can't be
    read now (this cycle does nothing, and the file is left alone)."""
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except ValueError:
        return {}
    except OSError:
        traceback.print_exc()
        return None
    return data if isinstance(data, dict) else {}


def _save(path: Path, data: dict) -> None:
    """Atomic and owner-only, the way the proactive store writes its files."""
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as handle:
            handle.write(json.dumps(data))
        os.chmod(tmp, 0o600)
        tmp.replace(path)
    except OSError:
        traceback.print_exc()


def _quiet() -> bool:
    from service import user_hours
    return user_hours.in_quiet_hours()


def _switched_on() -> bool:
    """Mail suggestions (Settings ▸ Privacy) on "Show important". Unknown is off."""
    try:
        from service.mail_memory import runner
        return runner.mode() == "live"
    except Exception:  # noqa: BLE001
        return False


def _publish(event: dict, dedupe_key: str) -> None:
    """Durable, like google_signin_expired: the app's delivery receipts acknowledge it once,
    and the dedupe key stops a second row for the same item."""
    from service.assistant.hub import hub
    hub.publish_sync(event, dedupe_key=dedupe_key)


def _text(key: str, words: str, now: float) -> None:
    """Also to the person's phone, when they chose Text me ▸ Urgent mail and texts (text_me.py).
    The same code-built sentence; never raises."""
    try:
        from service import text_me
        text_me.offer_urgent(key, words, now)
    except Exception:  # noqa: BLE001
        traceback.print_exc()


def step(survivors: list[dict], *, now: float, previous_as_of, store, quiet=None, switched_on=None,
         publish=None, path: Path | None = None) -> list[str]:
    """After a completed cycle: announce what qualifies and is new, within the limits. Returns
    the sentences published. `survivors` are the cycle's {"item", "result"} pairs."""
    path = path or _path(store)
    data = _load(path)
    if data is None:
        return []
    quiet = _quiet if quiet is None else quiet
    switched_on = _switched_on if switched_on is None else switched_on
    publish = _publish if publish is None else publish
    try:
        suppressed = set(store.suppressed_fingerprints())
        cleared_asks = set(store.cleared_asks())
    except Exception:  # noqa: BLE001 — unknown whether answered: announce nothing
        return []
    found: dict[str, tuple[str, float]] = {}
    for survivor in survivors:
        item = survivor.get("item") or {}
        ask = stable.ask_key(item)
        if ask is None or _gone(item, ask, suppressed, cleared_asks):
            continue
        words = qualifies(item, survivor.get("result"))
        if words:
            found[_hash(ask)] = (words, float(item["received_ts"]))
    sent = {k: float(v) for k, v in (data.get("sent") or {}).items() if now - float(v) < _KEEP_S}
    settled = {k: float(v) for k, v in (data.get("settled") or {}).items() if now - float(v) < _KEEP_S}
    # A held notice still standing waits on; one answered, cleared or gone is dropped for good.
    held = {k: float(v) for k, v in (data.get("held") or {}).items() if k in found}
    settled.update({k: now for k in data.get("held") or {} if k not in found})
    seen = set(data.get("seen") or [])
    last = data.get("as_of")
    stamps = [t for t in (previous_as_of, last) if isinstance(t, (int, float)) and not isinstance(t, bool)]
    backlog = "seen" not in data or not stamps or now - max(stamps) > LONG_GAP_S
    published: list[str] = []
    for key, (words, received) in sorted(found.items(), key=lambda kv: kv[1][1]):
        if key in sent or key in settled:
            continue
        stale = now - held[key] > HELD_MAX_S if key in held else now - received > FRESH_S
        if stale or (key not in held and (backlog or key in seen)):
            settled[key] = now           # old news: the Brief shows it
            held.pop(key, None)
            continue
        if not switched_on():
            settled[key] = now
            held.pop(key, None)
            continue
        recent = [t for t in sent.values() if now - t < 86400]
        if len(recent) >= DAILY_CAP:
            settled[key] = now
            held.pop(key, None)
            continue
        if quiet() or (recent and now - max(recent) < SPACING_S):
            held.setdefault(key, now)
            continue
        try:
            publish({"type": EVENT, "notice": key, "body": words, "received_ts": received},
                    "urgent:" + key)
        except Exception:  # noqa: BLE001 — not sent: tried again at the next cycle
            traceback.print_exc()
            held.setdefault(key, now)
            continue
        sent[key] = now
        held.pop(key, None)
        published.append(words)
        _text(key, words, now)
    newest = sorted(found, key=lambda k: -found[k][1])[:_SEEN_MAX]
    _save(path, {"as_of": now, "seen": newest, "sent": sent, "settled": settled, "held": held})
    return published


def after_cycle(survivors: list[dict], *, now: float, previous_as_of, store) -> None:
    """The cycle's hook, after it saved its state. Never raises."""
    try:
        step(survivors, now=now, previous_as_of=previous_as_of, store=store)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
